package com.personalassistant.app;

import com.getcapacitor.BridgeActivity;
import android.Manifest;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.webkit.WebSettings;
import android.webkit.WebView;
import androidx.annotation.NonNull;
import androidx.core.app.ActivityCompat;
import androidx.core.content.ContextCompat;

public class MainActivity extends BridgeActivity {
    private static final int LOCATION_PERMISSION_REQUEST = 100;

    @Override
    public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        allowMixedContent();
        requestLocationPermission();
    }

    @Override
    public void onStart() {
        super.onStart();
        // WebView 可能在 onCreate 时尚未完全就绪，onStart 再保险设置一次
        allowMixedContent();
    }

    /**
     * 放开混合内容限制。
     *
     * 背景：capacitor.config.ts 用 androidScheme:'https' 让本地页面以
     * https://localhost 源加载（避免 module script 被 CORS 拦成白屏）。
     * 但后端是局域网明文 HTTP（http://192.168.10.3:8000），Android WebView 默认
     * MIXED_CONTENT_NEVER_ALLOW 会把 "https 页 → http 接口" 的 fetch 当混合内容
     * 拦截，导致登录/注册 Failed to fetch。放开后 App 才能访问 http 后端。
     *
     * 仅用于本地/局域网自用场景；若后端改上 HTTPS，可移除此处。
     */
    private void allowMixedContent() {
        try {
            WebView webView = (getBridge() != null) ? getBridge().getWebView() : null;
            if (webView != null) {
                webView.getSettings().setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
            }
        } catch (Exception ignored) {
            // bridge/WebView 尚未就绪时跳过，onStart 会再尝试
        }
    }

    /**
     * 阶段10：运行时请求定位权限。
     *
     * Capacitor 的 BridgeWebChromeClient 会在网页调用 navigator.geolocation 时
     * 授予 WebView 层权限，但 Android 6+ 还要求 OS 层面已授予 ACCESS_FINE_LOCATION。
     * 这里在启动时主动申请；用户拒绝也不影响其它功能（天气助手会降级问城市）。
     */
    private void requestLocationPermission() {
        try {
            String[] perms = {
                Manifest.permission.ACCESS_FINE_LOCATION,
                Manifest.permission.ACCESS_COARSE_LOCATION
            };
            boolean granted = ContextCompat.checkSelfPermission(this, perms[0]) == PackageManager.PERMISSION_GRANTED;
            if (!granted) {
                ActivityCompat.requestPermissions(this, perms, LOCATION_PERMISSION_REQUEST);
            }
        } catch (Exception ignored) {
            // 任何异常都不应阻断启动
        }
    }

    @Override
    public void onRequestPermissionsResult(
            int requestCode, @NonNull String[] permissions, @NonNull int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        // 无需额外处理：结果由系统持久化，WebView 的 geolocation 即可使用
    }
}
