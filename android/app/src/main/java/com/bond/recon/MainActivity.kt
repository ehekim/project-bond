package com.bond.recon

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.webkit.*
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.webkit.WebViewAssetLoader
import org.json.JSONObject

/**
 * Custom WebView that keeps WebRTC/audio/JS timers active even when screen dims or locks.
 */
class BackgroundWebView(context: Context) : WebView(context) {
    override fun onWindowVisibilityChanged(visibility: Int) {
        if (visibility != View.GONE) {
            super.onWindowVisibilityChanged(visibility)
        } else {
            super.onWindowVisibilityChanged(View.VISIBLE)
        }
    }
}

/**
 * BOND // 007 Ultra-Minimal Lowkey Android Companion (v4.0.0)
 * - ZERO QR codes, ZERO tunnels, ZERO URLs, ZERO clutter.
 * - Serves embedded assets/phone.html over local HTTPS via WebViewAssetLoader
 *   (instant 0ms load, guaranteed getUserMedia camera/mic HTTPS context).
 * - Open PC + Open Phone -> Auto-connects via direct P2P WebRTC in ~2 seconds.
 */
class MainActivity : AppCompatActivity() {

    companion object {
        private const val LOCAL_APP_URL = "https://appassets.androidplatform.net/assets/phone.html"
    }

    private lateinit var webView: BackgroundWebView
    private lateinit var assetLoader: WebViewAssetLoader
    private var prevBrightness: Float = WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
    private var appLoaded: Boolean = false

    private val permLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) {
        startBondService()
        if (hasCorePermissions()) {
            loadPhoneApp()
        } else {
            showPermissionRequiredHtml()
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        assetLoader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()

        webView = BackgroundWebView(this).apply {
            setBackgroundColor(Color.parseColor("#050506"))
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false
            settings.mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            settings.cacheMode = WebSettings.LOAD_NO_CACHE
            settings.userAgentString = settings.userAgentString + " BondAndroidApp/${BuildConfig.VERSION_NAME}"

            webViewClient = object : WebViewClient() {
                override fun shouldInterceptRequest(
                    view: WebView,
                    request: WebResourceRequest
                ): WebResourceResponse? {
                    return assetLoader.shouldInterceptRequest(request.url)
                }

                override fun onPageFinished(view: WebView?, url: String?) {
                    super.onPageFinished(view, url)
                    pushBleStateToJs(BondForegroundService.isBleConnected())
                }
            }

            webChromeClient = object : WebChromeClient() {
                override fun onPermissionRequest(request: PermissionRequest) {
                    runOnUiThread {
                        if (!hasCorePermissions()) {
                            request.deny()
                            requestAllPermissions()
                            return@runOnUiThread
                        }
                        try {
                            request.grant(request.resources)
                        } catch (_: Throwable) {
                        }
                    }
                }

                override fun onGeolocationPermissionsShowPrompt(
                    origin: String?,
                    callback: GeolocationPermissions.Callback?
                ) {
                    callback?.invoke(origin, true, false)
                }
            }

            addJavascriptInterface(BondJsBridge(), "BondAndroid")
        }

        setContentView(webView)

        BondForegroundService.bleStateListener = { connected ->
            runOnUiThread { pushBleStateToJs(connected) }
        }
        BondForegroundService.bleTelemetryListener = { json ->
            runOnUiThread { pushBleTelemetryToJs(json) }
        }

        if (hasCorePermissions()) {
            startBondService()
            loadPhoneApp()
        } else {
            showPermissionRequiredHtml()
            requestAllPermissions()
        }
    }

    override fun onResume() {
        super.onResume()
        if (!appLoaded && hasCorePermissions()) {
            startBondService()
            loadPhoneApp()
        }
    }

    override fun onDestroy() {
        BondForegroundService.bleStateListener = null
        BondForegroundService.bleTelemetryListener = null
        stopService(Intent(this, BondForegroundService::class.java))
        webView.destroy()
        super.onDestroy()
    }

    private fun hasCorePermissions(): Boolean {
        val camMic = ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        val bt = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            ContextCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_SCAN) == PackageManager.PERMISSION_GRANTED &&
                ContextCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED
        } else {
            ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED
        }
        return camMic && bt
    }

    private fun loadPhoneApp() {
        runOnUiThread {
            if (!appLoaded) {
                appLoaded = true
                webView.loadUrl(LOCAL_APP_URL)
            }
        }
    }

    private fun showPermissionRequiredHtml() {
        runOnUiThread {
            appLoaded = false
            val html = """
                <!DOCTYPE html><html><body style="background:#050506;color:#E8ECEF;font-family:monospace;
                display:flex;flex-direction:column;align-items:center;justify-content:center;height:92vh;
                text-align:center;padding:24px;margin:0;gap:16px;">
                <div style="font-size:15px;letter-spacing:4px;font-weight:700;">BOND</div>
                <div style="font-size:11px;color:#7C858E;line-height:1.6;max-width:260px;">
                Kamera, Mikrofon ve Bluetooth izni gerekli.
                </div>
                <button onclick="BondAndroid.requestPermissionsAgain()" style="background:#E62E2D;color:#fff;border:1px solid rgba(255,255,255,0.35);
                padding:13px 26px;font-family:monospace;font-size:11.5px;font-weight:700;letter-spacing:2px;">
                İZİNLERİ VER
                </button>
                <button onclick="BondAndroid.openAppSettings()" style="background:transparent;color:#7C858E;border:1px solid rgba(232,236,239,0.16);
                padding:9px 18px;font-family:monospace;font-size:10px;letter-spacing:1.4px;">
                AYARLAR
                </button>
                </body></html>
            """.trimIndent()
            webView.loadDataWithBaseURL(null, html, "text/html", "utf-8", null)
        }
    }

    private fun pushBleStateToJs(connected: Boolean) {
        webView.evaluateJavascript(
            "if (window.onNativeBleState) { window.onNativeBleState(${if (connected) "true" else "false"}); }",
            null
        )
    }

    private fun pushBleTelemetryToJs(json: String) {
        val quoted = JSONObject.quote(json)
        webView.evaluateJavascript(
            "if (window.onNativeBleTelemetry) { window.onNativeBleTelemetry($quoted); }",
            null
        )
    }

    private fun requestAllPermissions() {
        val perms = mutableListOf(
            Manifest.permission.CAMERA,
            Manifest.permission.RECORD_AUDIO,
            Manifest.permission.ACCESS_FINE_LOCATION
        )
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            perms.add(Manifest.permission.BLUETOOTH_SCAN)
            perms.add(Manifest.permission.BLUETOOTH_CONNECT)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            perms.add(Manifest.permission.POST_NOTIFICATIONS)
        }

        val missing = perms.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isNotEmpty()) {
            permLauncher.launch(missing.toTypedArray())
        } else {
            startBondService()
            loadPhoneApp()
        }
    }

    private fun startBondService() {
        val intent = Intent(this, BondForegroundService::class.java)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(intent)
            } else {
                startService(intent)
            }
        } catch (_: Throwable) {
        }
    }

    private fun setNativeStealthMode(enabled: Boolean) {
        runOnUiThread {
            val lp = window.attributes
            if (enabled) {
                prevBrightness = lp.screenBrightness
                lp.screenBrightness = 0.005f
                window.attributes = lp
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    window.insetsController?.let { ctrl ->
                        ctrl.hide(WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars())
                        ctrl.systemBarsBehavior =
                            WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                    }
                } else {
                    @Suppress("DEPRECATION")
                    window.decorView.systemUiVisibility = (
                        View.SYSTEM_UI_FLAG_FULLSCREEN or
                            View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
                            View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                        )
                }
            } else {
                lp.screenBrightness = prevBrightness
                window.attributes = lp
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    window.insetsController?.show(
                        WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars()
                    )
                } else {
                    @Suppress("DEPRECATION")
                    window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_VISIBLE
                }
            }
        }
    }

    inner class BondJsBridge {
        @JavascriptInterface
        fun isNativeApp(): Boolean = true

        @JavascriptInterface
        fun isBleConnected(): Boolean = BondForegroundService.isBleConnected()

        @JavascriptInterface
        fun getBleStatus(): String = BondForegroundService.getBleStatusText()

        @JavascriptInterface
        fun sendBle(cmd: String) {
            BondForegroundService.sendBleCommand(cmd)
        }

        @JavascriptInterface
        fun reconnectBle() {
            BondForegroundService.reconnectBle()
        }

        @JavascriptInterface
        fun setStealth(enabled: Boolean) {
            setNativeStealthMode(enabled)
        }

        @JavascriptInterface
        fun requestPermissionsAgain() {
            runOnUiThread { requestAllPermissions() }
        }

        @JavascriptInterface
        fun openAppSettings() {
            runOnUiThread {
                val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).apply {
                    data = Uri.fromParts("package", packageName, null)
                }
                startActivity(intent)
            }
        }
    }
}
