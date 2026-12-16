package com.bond.recon

import android.annotation.SuppressLint
import android.bluetooth.*
import android.bluetooth.le.BluetoothLeScanner
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.ParcelUuid
import org.json.JSONObject
import java.nio.charset.StandardCharsets
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Production-hardened Native Android BLE GATT client for BOND-ROBOT (ESP32-C3 Mini):
 * - Broad multi-vendor scan matching (works across Samsung, Xiaomi, Pixel, Huawei, Oppo)
 * - MTU-247 negotiation with automatic 1.5s discoverServices() fallback (fixes MTU hangs!)
 * - Serialized low-latency drive/turret write queue
 * - Built-in flow-controlled Wireless BLE OTA Firmware Flasher!
 */
@SuppressLint("MissingPermission")
class BleRobotBridge(
    private val context: Context,
    private val onStateChanged: (Boolean) -> Unit,
    private val onTelemetry: (String) -> Unit
) {
    companion object {
        val SERVICE_UUID: UUID  = UUID.fromString("b0070000-1962-4007-b007-000000000001")
        val CHAR_RX_UUID: UUID  = UUID.fromString("b0070001-1962-4007-b007-000000000001")
        val CHAR_TX_UUID: UUID  = UUID.fromString("b0070002-1962-4007-b007-000000000001")
        val CHAR_OTA_UUID: UUID = UUID.fromString("b0070003-1962-4007-b007-000000000001")
        val CCCD_UUID: UUID     = UUID.fromString("00002902-0000-1000-8000-00805f9b34fb")
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val btManager: BluetoothManager? =
        context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager
    private val adapter: BluetoothAdapter? get() = btManager?.adapter

    private var scanner: BluetoothLeScanner? = null
    private var scanning = false
    private var connecting = false
    private var servicesDiscovered = false
    private var gatt: BluetoothGatt? = null
    private var rxChar: BluetoothGattCharacteristic? = null
    private var txChar: BluetoothGattCharacteristic? = null
    private var otaChar: BluetoothGattCharacteristic? = null
    private var currentMtu: Int = 23

    @Volatile
    var isConnected: Boolean = false
        private set

    @Volatile
    var statusText: String = "ARANIYOR"
        private set

    @Volatile
    var robotFirmwareVersion: String = ""
        private set

    @Volatile
    var otaInProgress: Boolean = false
        private set

    private var stopped = false
    private val writeQueue = ArrayDeque<String>()
    private var writeBusy = false

    // OTA synchronization primitives
    private var otaWriteLatch: CountDownLatch? = null
    private var otaWriteOk: Boolean = false
    private var otaReadyLatch: CountDownLatch? = null
    private var otaReadyOk: Boolean = false
    private var otaAckLatch: CountDownLatch? = null
    private var otaAckOffset: Int = 0
    private var otaDoneLatch: CountDownLatch? = null
    private var otaDoneOk: Boolean = false
    private var otaErrorMsg: String = ""

    fun startAutoConnect() {
        stopped = false
        if (isConnected || connecting) return
        startScan()
    }

    fun reconnectNow() {
        stopped = false
        otaInProgress = false
        closeGatt()
        startScan()
    }

    fun stop() {
        stopped = true
        otaInProgress = false
        stopScan()
        closeGatt()
    }

    fun sendCommand(cmd: String): Boolean {
        if (!isConnected || cmd.isEmpty() || otaInProgress) return false
        mainHandler.post {
            if (cmd.startsWith("D ")) {
                writeQueue.removeAll { it.startsWith("D ") }
            }
            if (writeQueue.size >= 16) {
                writeQueue.removeFirst()
            }
            writeQueue.addLast(cmd)
            drainWriteQueue()
        }
        return true
    }

    private fun drainWriteQueue() {
        if (writeBusy || writeQueue.isEmpty() || otaInProgress) return
        val g = gatt ?: run { writeQueue.clear(); return }
        val ch = rxChar ?: run { writeQueue.clear(); return }
        if (!isConnected) { writeQueue.clear(); return }

        val cmd = writeQueue.removeFirst()
        val payload = cmd.toByteArray(StandardCharsets.UTF_8)
        writeBusy = true
        var ok = writeCharInternal(g, ch, payload, BluetoothGattCharacteristic.WRITE_TYPE_NO_RESPONSE)
        if (!ok) {
            ok = writeCharInternal(g, ch, payload, BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT)
        }
        mainHandler.postDelayed({
            writeBusy = false
            drainWriteQueue()
        }, if (ok) 18L else 36L)
    }

    private fun writeCharInternal(
        g: BluetoothGatt,
        ch: BluetoothGattCharacteristic,
        payload: ByteArray,
        writeType: Int
    ): Boolean {
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                g.writeCharacteristic(ch, payload, writeType) == BluetoothStatusCodes.SUCCESS
            } else {
                @Suppress("DEPRECATION")
                ch.writeType = writeType
                @Suppress("DEPRECATION")
                ch.value = payload
                @Suppress("DEPRECATION")
                g.writeCharacteristic(ch)
            }
        } catch (_: Throwable) {
            false
        }
    }

    /**
     * Streams a verified ESP32-C3 firmware binary wirelessly over 2 cm BLE with flow control.
     * MUST be called from a background thread (not main thread).
     */
    fun performBleOta(
        firmwareBytes: ByteArray,
        onProgress: (percent: Int, statusText: String) -> Unit
    ): Pair<Boolean, String> {
        val g = gatt
        val rx = rxChar
        val ota = otaChar
        if (!isConnected || g == null || rx == null) {
            return false to "Robot BLE bağlı değil!"
        }
        if (ota == null) {
            return false to "Robottaki eski yazılım kablosuz OTA desteklemiyor. Önce USB ile v2.0 yazılımını 1 kez yükle."
        }
        if (otaInProgress) {
            return false to "Güncelleme zaten devam ediyor."
        }

        otaInProgress = true
        otaErrorMsg = ""
        writeQueue.clear()

        try {
            onProgress(1, "ESP32-C3 OTA flash hazırlanıyor...")
            otaReadyLatch = CountDownLatch(1)
            otaReadyOk = false
            if (!sendSyncRx(g, rx, "O START ${firmwareBytes.size}")) {
                return false to "OTA başlatma komutu gönderilemedi."
            }
            if (otaReadyLatch?.await(10, TimeUnit.SECONDS) != true || !otaReadyOk) {
                return false to (if (otaErrorMsg.isNotEmpty()) "ESP32 OTA hatası: $otaErrorMsg" else "ESP32 OTA yanıt vermedi.")
            }

            // Pick optimal chunk size based on negotiated MTU (up to 200 bytes cleanly)
            val chunkSize = (currentMtu - 5).coerceIn(20, 200)
            val total = firmwareBytes.size
            var sent = 0
            var bytesSinceAck = 0
            otaAckOffset = 0

            while (sent < total) {
                if (!isConnected || stopped) {
                    return false to "Güncelleme sırasında BLE bağlantısı koptu."
                }
                if (otaErrorMsg.isNotEmpty()) {
                    return false to "ESP32 yazma hatası: $otaErrorMsg"
                }

                val end = minOf(sent + chunkSize, total)
                val slice = firmwareBytes.copyOfRange(sent, end)
                val needAck = (bytesSinceAck + slice.size >= 1024) || (end == total)
                if (needAck) {
                    otaAckLatch = CountDownLatch(1)
                }

                var chunkOk = false
                for (attempt in 0 until 3) {
                    otaWriteLatch = CountDownLatch(1)
                    otaWriteOk = false
                    val started = writeCharInternal(g, ota, slice, BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT)
                    if (started && otaWriteLatch?.await(4, TimeUnit.SECONDS) == true && otaWriteOk) {
                        chunkOk = true
                        break
                    }
                    Thread.sleep(60)
                }
                if (!chunkOk) {
                    sendSyncRx(g, rx, "O ABORT")
                    return false to "BLE paket aktarımı kesildi ($sent / $total B)."
                }

                sent = end
                bytesSinceAck += slice.size

                if (needAck) {
                    otaAckLatch?.await(5, TimeUnit.SECONDS)
                    bytesSinceAck = 0
                }

                val pct = ((sent.toLong() * 96L) / total.toLong()).toInt().coerceIn(2, 96)
                onProgress(pct, "Robota yazılıyor: %$pct (${sent / 1024}/${total / 1024} KB)")
            }

            onProgress(98, "Doğrulanıyor ve robot yeniden başlatılıyor...")
            otaDoneLatch = CountDownLatch(1)
            otaDoneOk = false
            sendSyncRx(g, rx, "O END")
            if (otaDoneLatch?.await(12, TimeUnit.SECONDS) != true || !otaDoneOk) {
                return false to (if (otaErrorMsg.isNotEmpty()) "Doğrulama hatası: $otaErrorMsg" else "OTA tamamlama onayı alınamadı.")
            }

            onProgress(100, "Robot güncellendi! Yeniden bağlanıyor...")
            return true to "Robot yazılımı başarıyla güncellendi!"
        } catch (t: Throwable) {
            return false to (t.message ?: "OTA beklenmeyen hata")
        } finally {
            otaInProgress = false
            otaWriteLatch = null
            otaReadyLatch = null
            otaAckLatch = null
            otaDoneLatch = null
        }
    }

    private fun sendSyncRx(g: BluetoothGatt, rx: BluetoothGattCharacteristic, cmd: String): Boolean {
        otaWriteLatch = CountDownLatch(1)
        otaWriteOk = false
        val started = writeCharInternal(
            g,
            rx,
            cmd.toByteArray(StandardCharsets.UTF_8),
            BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT
        )
        if (!started) return false
        otaWriteLatch?.await(3, TimeUnit.SECONDS)
        return true
    }

    private fun startScan() {
        if (stopped || scanning || isConnected || connecting) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val scanOk = context.checkSelfPermission(android.Manifest.permission.BLUETOOTH_SCAN) ==
                android.content.pm.PackageManager.PERMISSION_GRANTED
            val connOk = context.checkSelfPermission(android.Manifest.permission.BLUETOOTH_CONNECT) ==
                android.content.pm.PackageManager.PERMISSION_GRANTED
            if (!scanOk || !connOk) {
                statusText = "BT İZNİ YOK"
                mainHandler.post { onStateChanged(false) }
                scheduleRetry(2500)
                return
            }
        }
        val adp = adapter
        if (adp == null || !adp.isEnabled) {
            statusText = "BT KAPALI"
            mainHandler.post { onStateChanged(false) }
            scheduleRetry(2500)
            return
        }
        scanner = adp.bluetoothLeScanner
        val sc = scanner ?: run {
            statusText = "BT KAPALI"
            scheduleRetry(2500)
            return
        }

        val settings = ScanSettings.Builder()
            .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
            .build()

        try {
            scanning = true
            statusText = "ARANIYOR"
            // Broad scan filtered in callback: avoids vendor-specific 128-bit UUID hardware filter bugs!
            sc.startScan(null, settings, scanCallback)
            mainHandler.postDelayed({
                if (scanning && !isConnected && !connecting && !stopped) {
                    stopScan()
                    scheduleRetry(1500)
                }
            }, 9000)
        } catch (_: Throwable) {
            scanning = false
            statusText = "BT HATA"
            scheduleRetry(2500)
        }
    }

    private fun stopScan() {
        if (!scanning) return
        scanning = false
        try {
            scanner?.stopScan(scanCallback)
        } catch (_: Throwable) {
        }
    }

    private fun scheduleRetry(delayMs: Long) {
        if (stopped || isConnected) return
        mainHandler.postDelayed({ startScan() }, delayMs)
    }

    private fun closeGatt() {
        isConnected = false
        connecting = false
        servicesDiscovered = false
        rxChar = null
        txChar = null
        otaChar = null
        currentMtu = 23
        try {
            gatt?.disconnect()
            gatt?.close()
        } catch (_: Throwable) {
        }
        gatt = null
        mainHandler.post { onStateChanged(false) }
    }

    private val scanCallback = object : ScanCallback() {
        override fun onScanResult(callbackType: Int, result: ScanResult) {
            if (isConnected || connecting || stopped) return
            val dev = result.device ?: return
            val name = result.scanRecord?.deviceName ?: dev.name ?: ""
            val hasSvc = result.scanRecord?.serviceUuids?.any { it == ParcelUuid(SERVICE_UUID) } == true
            if (name.startsWith("BOND", ignoreCase = true) || hasSvc) {
                stopScan()
                connectToDevice(dev)
            }
        }

        override fun onScanFailed(errorCode: Int) {
            scanning = false
            scheduleRetry(2500)
        }
    }

    private fun connectToDevice(device: BluetoothDevice) {
        if (stopped) return
        closeGatt()
        connecting = true
        try {
            gatt = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                device.connectGatt(context, false, gattCallback, BluetoothDevice.TRANSPORT_LE)
            } else {
                device.connectGatt(context, false, gattCallback)
            }
            // Connection attempt watchdog (8s) so a dropped handshake never stalls BLE forever
            mainHandler.postDelayed({
                if (connecting && !isConnected && !stopped) {
                    closeGatt()
                    scheduleRetry(1500)
                }
            }, 8000)
        } catch (_: Throwable) {
            connecting = false
            scheduleRetry(2000)
        }
    }

    private val discoverTriggered = AtomicBoolean(false)

    private fun triggerDiscoverServices(g: BluetoothGatt) {
        if (discoverTriggered.compareAndSet(false, true)) {
            try {
                g.discoverServices()
            } catch (_: Throwable) {
                closeGatt()
                scheduleRetry(1500)
            }
        }
    }

    private fun handleIncomingNotify(text: String) {
        try {
            val obj = JSONObject(text)
            val fw = obj.optString("v", "")
            if (fw.isNotEmpty()) {
                robotFirmwareVersion = fw
            }
            if (obj.has("ota")) {
                when (obj.optString("ota")) {
                    "ready" -> {
                        otaReadyOk = true
                        otaReadyLatch?.countDown()
                    }
                    "ack" -> {
                        otaAckOffset = obj.optInt("off", otaAckOffset)
                        otaAckLatch?.countDown()
                    }
                    "ok" -> {
                        otaDoneOk = true
                        otaDoneLatch?.countDown()
                    }
                    "err" -> {
                        otaErrorMsg = obj.optString("msg", "unknown")
                        otaReadyLatch?.countDown()
                        otaAckLatch?.countDown()
                        otaDoneLatch?.countDown()
                    }
                }
                return
            }
        } catch (_: Throwable) {
        }
        mainHandler.post { onTelemetry(text) }
    }

    private val gattCallback = object : BluetoothGattCallback() {
        override fun onConnectionStateChange(g: BluetoothGatt, status: Int, newState: Int) {
            if (newState == BluetoothProfile.STATE_CONNECTED && status == BluetoothGatt.GATT_SUCCESS) {
                discoverTriggered.set(false)
                servicesDiscovered = false
                try {
                    g.requestConnectionPriority(BluetoothGatt.CONNECTION_PRIORITY_HIGH)
                    val mtuRequested = g.requestMtu(247)
                    if (!mtuRequested) {
                        triggerDiscoverServices(g)
                    } else {
                        // Safety fallback for phones where onMtuChanged never fires!
                        mainHandler.postDelayed({
                            if (!servicesDiscovered && gatt == g) {
                                triggerDiscoverServices(g)
                            }
                        }, 1500)
                    }
                } catch (_: Throwable) {
                    triggerDiscoverServices(g)
                }
            } else {
                otaWriteLatch?.countDown()
                otaReadyLatch?.countDown()
                otaAckLatch?.countDown()
                otaDoneLatch?.countDown()
                closeGatt()
                scheduleRetry(1600)
            }
        }

        override fun onMtuChanged(g: BluetoothGatt, mtu: Int, status: Int) {
            if (status == BluetoothGatt.GATT_SUCCESS && mtu >= 23) {
                currentMtu = mtu
            }
            triggerDiscoverServices(g)
        }

        override fun onServicesDiscovered(g: BluetoothGatt, status: Int) {
            servicesDiscovered = true
            connecting = false
            if (status != BluetoothGatt.GATT_SUCCESS) {
                closeGatt()
                scheduleRetry(1800)
                return
            }
            val svc = g.getService(SERVICE_UUID)
            if (svc == null) {
                closeGatt()
                scheduleRetry(1800)
                return
            }
            rxChar = svc.getCharacteristic(CHAR_RX_UUID)
            txChar = svc.getCharacteristic(CHAR_TX_UUID)
            otaChar = svc.getCharacteristic(CHAR_OTA_UUID)

            val tx = txChar
            if (tx != null) {
                g.setCharacteristicNotification(tx, true)
                val cccd = tx.getDescriptor(CCCD_UUID)
                if (cccd != null) {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                        g.writeDescriptor(cccd, BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE)
                    } else {
                        @Suppress("DEPRECATION")
                        cccd.value = BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE
                        @Suppress("DEPRECATION")
                        g.writeDescriptor(cccd)
                    }
                }
            }

            isConnected = (rxChar != null)
            statusText = if (isConnected) "BLE AKTİF" else "ARANIYOR"
            mainHandler.post { onStateChanged(isConnected) }
            mainHandler.postDelayed({ sendCommand("P") }, 250)
        }

        override fun onCharacteristicWrite(
            g: BluetoothGatt,
            characteristic: BluetoothGattCharacteristic,
            status: Int
        ) {
            otaWriteOk = (status == BluetoothGatt.GATT_SUCCESS)
            otaWriteLatch?.countDown()
        }

        @Deprecated("Deprecated in API 33")
        override fun onCharacteristicChanged(
            g: BluetoothGatt,
            characteristic: BluetoothGattCharacteristic
        ) {
            if (characteristic.uuid == CHAR_TX_UUID) {
                @Suppress("DEPRECATION")
                val bytes = characteristic.value ?: return
                handleIncomingNotify(String(bytes, StandardCharsets.UTF_8))
            }
        }

        override fun onCharacteristicChanged(
            g: BluetoothGatt,
            characteristic: BluetoothGattCharacteristic,
            value: ByteArray
        ) {
            if (characteristic.uuid == CHAR_TX_UUID) {
                handleIncomingNotify(String(value, StandardCharsets.UTF_8))
            }
        }
    }
}
