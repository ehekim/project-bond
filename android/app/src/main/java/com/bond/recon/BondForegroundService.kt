package com.bond.recon

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat

/**
 * Android 14/15 crash-proof Foreground Service that keeps Camera, Mic, Wi-Fi/4G,
 * 2 cm BLE, and Wireless BLE OTA running cleanly even when the screen locks!
 */
class BondForegroundService : Service() {

    companion object {
        private const val CHANNEL_ID = "bond_recon_channel"
        private const val NOTIF_ID = 7007

        @Volatile
        var instance: BondForegroundService? = null
            private set

        @Volatile
        var bleStateListener: ((Boolean) -> Unit)? = null

        @Volatile
        var bleTelemetryListener: ((String) -> Unit)? = null

        fun sendBleCommand(cmd: String): Boolean {
            return instance?.bleBridge?.sendCommand(cmd) ?: false
        }

        fun isBleConnected(): Boolean {
            return instance?.bleBridge?.isConnected ?: false
        }

        fun getBleStatusText(): String {
            return instance?.bleBridge?.statusText ?: "ARANIYOR"
        }

        fun getRobotFirmwareVersion(): String {
            return instance?.bleBridge?.robotFirmwareVersion ?: ""
        }

        fun reconnectBle() {
            instance?.bleBridge?.reconnectNow()
        }

        fun performRobotOta(
            firmwareBytes: ByteArray,
            onProgress: (Int, String) -> Unit
        ): Pair<Boolean, String> {
            val bridge = instance?.bleBridge ?: return false to "Servis aktif değil."
            return bridge.performBleOta(firmwareBytes, onProgress)
        }
    }

    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    var bleBridge: BleRobotBridge? = null
        private set

    override fun onCreate() {
        super.onCreate()
        instance = this
        createNotificationChannel()
        startForegroundSafe()
        acquireLocks()

        bleBridge = BleRobotBridge(
            context = this,
            onStateChanged = { connected ->
                updateNotification(connected)
                bleStateListener?.invoke(connected)
            },
            onTelemetry = { json ->
                bleTelemetryListener?.invoke(json)
            }
        )
        bleBridge?.startAutoConnect()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // Re-promote foreground service types once user grants camera/mic/BLE permissions!
        startForegroundSafe()
        bleBridge?.startAutoConnect()
        return START_STICKY
    }

    override fun onDestroy() {
        bleBridge?.stop()
        bleBridge = null
        releaseLocks()
        instance = null
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun hasPerm(p: String): Boolean =
        ContextCompat.checkSelfPermission(this, p) == PackageManager.PERMISSION_GRANTED

    private fun startForegroundSafe() {
        val notif = buildNotification(bleBridge?.isConnected == true)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            // dataSync is ALWAYS permitted without runtime permissions — prevents Android 14 SecurityException crashes!
            var types = ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                if (hasPerm(Manifest.permission.CAMERA)) {
                    types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA
                }
                if (hasPerm(Manifest.permission.RECORD_AUDIO)) {
                    types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
                }
            }
            val hasBt = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                hasPerm(Manifest.permission.BLUETOOTH_CONNECT)
            } else {
                true
            }
            if (hasBt) {
                types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
            }
            try {
                startForeground(NOTIF_ID, notif, types)
                return
            } catch (_: Throwable) {
                try {
                    startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
                    return
                } catch (_: Throwable) {
                }
            }
        }
        try {
            startForeground(NOTIF_ID, notif)
        } catch (_: Throwable) {
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(
                CHANNEL_ID,
                "BOND Recon Bağlantısı",
                NotificationManager.IMPORTANCE_LOW
            )
            ch.description = "Kamera, ses, Bluetooth ve kablosuz güncellemeleri kesintisiz tutar."
            val nm = getSystemService(NotificationManager::class.java)
            nm?.createNotificationChannel(ch)
        }
    }

    private fun buildNotification(bleConnected: Boolean): Notification {
        val openIntent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val piFlags = PendingIntent.FLAG_UPDATE_CURRENT or
            (if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) PendingIntent.FLAG_IMMUTABLE else 0)
        val pending = PendingIntent.getActivity(this, 0, openIntent, piFlags)

        val statusText = if (bleConnected) {
            "Robot BLE bağlı · Kamera & Ses aktif"
        } else {
            "BOND-ROBOT aranıyor · Kamera & Ses aktif"
        }

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("BOND // 007 AKTİF (v${BuildConfig.VERSION_NAME})")
            .setContentText(statusText)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setOngoing(true)
            .setContentIntent(pending)
            .build()
    }

    private fun updateNotification(bleConnected: Boolean) {
        try {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            nm?.notify(NOTIF_ID, buildNotification(bleConnected))
        } catch (_: Throwable) {
        }
    }

    private fun acquireLocks() {
        try {
            val pm = getSystemService(Context.POWER_SERVICE) as? PowerManager
            wakeLock = pm?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "BOND::ReconWakeLock")?.apply {
                acquire()
            }
        } catch (_: Throwable) {
        }
        try {
            val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
            @Suppress("DEPRECATION")
            val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                WifiManager.WIFI_MODE_FULL_LOW_LATENCY
            } else {
                WifiManager.WIFI_MODE_FULL_HIGH_PERF
            }
            wifiLock = wm?.createWifiLock(mode, "BOND::WifiLock")?.apply {
                acquire()
            }
        } catch (_: Throwable) {
        }
    }

    private fun releaseLocks() {
        try {
            if (wakeLock?.isHeld == true) wakeLock?.release()
        } catch (_: Throwable) {
        }
        try {
            if (wifiLock?.isHeld == true) wifiLock?.release()
        } catch (_: Throwable) {
        }
    }
}
