package com.bond.recon

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

data class UpdateInfo(
    val sourceBaseUrl: String,
    val apkVersionCode: Int,
    val apkVersionName: String,
    val apkUrl: String,
    val apkAvailable: Boolean,
    val firmwareVersion: String,
    val firmwareUrl: String,
    val firmwareAvailable: Boolean,
    val firmwareSize: Int,
    val firmwareSha256: String,
    val notes: String
)

/**
 * Over-The-Air (OTA) Internet Updater for BOTH Bond.apk AND ESP32-C3 Robot Firmware!
 * Supports:
 *  1) Connected Bond server (<https_tunnel>/api/version)
 *  2) Any public Internet / GitHub Releases manifest JSON URL
 */
object BondUpdater {

    fun extractBaseUrl(phoneOrBaseUrl: String): String {
        val trimmed = phoneOrBaseUrl.trim()
        if (trimmed.isEmpty()) return ""
        return try {
            val u = URL(if (trimmed.startsWith("http")) trimmed else "https://$trimmed")
            val portPart = if (u.port != -1 && u.port != u.defaultPort) ":${u.port}" else ""
            "${u.protocol}://${u.host}$portPart"
        } catch (_: Throwable) {
            ""
        }
    }

    fun resolveUrl(baseUrl: String, maybeRelative: String): String {
        val raw = maybeRelative.trim()
        if (raw.isEmpty()) return ""
        if (raw.startsWith("http://") || raw.startsWith("https://")) return raw
        val base = baseUrl.trimEnd('/')
        return if (raw.startsWith("/")) "$base$raw" else "$base/$raw"
    }

    fun fetchUpdateInfo(serverPhoneUrl: String, customManifestUrl: String): UpdateInfo? {
        val candidates = mutableListOf<Pair<String, String>>()
        val custom = customManifestUrl.trim()
        if (custom.isNotEmpty()) {
            val base = extractBaseUrl(custom)
            candidates.add(custom to base)
        }
        val serverBase = extractBaseUrl(serverPhoneUrl)
        if (serverBase.isNotEmpty()) {
            candidates.add("$serverBase/api/version" to serverBase)
        }

        for ((manifestUrl, base) in candidates) {
            try {
                val jsonText = httpGetText(manifestUrl, 8000)
                val obj = JSONObject(jsonText)
                val apkUrl = resolveUrl(base, obj.optString("apk_url", ""))
                val fwUrl = resolveUrl(base, obj.optString("firmware_url", ""))
                return UpdateInfo(
                    sourceBaseUrl = base,
                    apkVersionCode = obj.optInt("apk_version_code", 0),
                    apkVersionName = obj.optString("apk_version_name", ""),
                    apkUrl = apkUrl,
                    apkAvailable = obj.optBoolean("apk_available", apkUrl.isNotEmpty()),
                    firmwareVersion = obj.optString("firmware_version", ""),
                    firmwareUrl = fwUrl,
                    firmwareAvailable = obj.optBoolean("firmware_available", fwUrl.isNotEmpty()),
                    firmwareSize = obj.optInt("firmware_size", 0),
                    firmwareSha256 = obj.optString("firmware_sha256", ""),
                    notes = obj.optString("notes", "")
                )
            } catch (_: Throwable) {
                // Try next source
            }
        }
        return null
    }

    fun downloadApkToCache(
        context: Context,
        apkUrl: String,
        onProgress: (Int) -> Unit
    ): File {
        val dir = File(context.cacheDir, "updates").apply { mkdirs() }
        val outFile = File(dir, "Bond-update.apk")
        val conn = (URL(apkUrl).openConnection() as HttpURLConnection).apply {
            connectTimeout = 15000
            readTimeout = 30000
            instanceFollowRedirects = true
            setRequestProperty("User-Agent", "BondAndroid/${BuildConfig.VERSION_NAME}")
        }
        try {
            if (conn.responseCode !in 200..299) {
                throw RuntimeException("HTTP ${conn.responseCode}")
            }
            val total = conn.contentLengthLong
            var readTotal = 0L
            conn.inputStream.use { inp ->
                FileOutputStream(outFile).use { out ->
                    val buf = ByteArray(16 * 1024)
                    while (true) {
                        val n = inp.read(buf)
                        if (n <= 0) break
                        out.write(buf, 0, n)
                        readTotal += n
                        if (total > 0) {
                            onProgress(((readTotal * 100) / total).toInt().coerceIn(0, 100))
                        }
                    }
                }
            }
            onProgress(100)
            return outFile
        } finally {
            conn.disconnect()
        }
    }

    fun launchApkInstaller(context: Context, apkFile: File): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            !context.packageManager.canRequestPackageInstalls()
        ) {
            val intent = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES).apply {
                data = Uri.parse("package:${context.packageName}")
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            context.startActivity(intent)
            return false
        }
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", apkFile)
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, "application/vnd.android.package-archive")
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        context.startActivity(intent)
        return true
    }

    fun downloadFirmwareBytes(
        fwUrl: String,
        expectedSha256: String,
        onProgress: (Int) -> Unit
    ): ByteArray {
        val conn = (URL(fwUrl).openConnection() as HttpURLConnection).apply {
            connectTimeout = 15000
            readTimeout = 30000
            instanceFollowRedirects = true
            setRequestProperty("User-Agent", "BondAndroid/${BuildConfig.VERSION_NAME}")
        }
        try {
            if (conn.responseCode !in 200..299) {
                throw RuntimeException("HTTP ${conn.responseCode}")
            }
            val total = conn.contentLengthLong
            val baos = ByteArrayOutputStream()
            val buf = ByteArray(16 * 1024)
            var got = 0L
            conn.inputStream.use { inp ->
                while (true) {
                    val n = inp.read(buf)
                    if (n <= 0) break
                    baos.write(buf, 0, n)
                    got += n
                    if (total > 0) {
                        onProgress(((got * 100) / total).toInt().coerceIn(0, 100))
                    }
                }
            }
            val bytes = baos.toByteArray()
            if (bytes.size < 65536) {
                throw RuntimeException("Firmware dosyası geçersiz (${bytes.size} B)")
            }
            if (expectedSha256.isNotEmpty()) {
                val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
                val hex = digest.joinToString("") { "%02x".format(it) }
                if (!hex.equals(expectedSha256.trim(), ignoreCase = true)) {
                    throw RuntimeException("SHA-256 doğrulaması başarısız!")
                }
            }
            onProgress(100)
            return bytes
        } finally {
            conn.disconnect()
        }
    }

    private fun httpGetText(urlStr: String, timeoutMs: Int): String {
        val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
            connectTimeout = timeoutMs
            readTimeout = timeoutMs
            instanceFollowRedirects = true
            setRequestProperty("User-Agent", "BondAndroid/${BuildConfig.VERSION_NAME}")
        }
        try {
            if (conn.responseCode !in 200..299) {
                throw RuntimeException("HTTP ${conn.responseCode}")
            }
            return conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
        } finally {
            conn.disconnect()
        }
    }
}
