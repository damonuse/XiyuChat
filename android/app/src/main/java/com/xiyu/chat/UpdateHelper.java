package com.xiyu.chat;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.ProgressDialog;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 安卓端自动更新：查 GitHub 最新版本 → 按 CPU 架构挑对应 APK → 下载 → 交给系统安装器。
 * 和桌面端一样走 gh-proxy 这类公开镜像，国内网络不挂梯子也能下。
 * 不自动装：Android 装应用必须由用户在系统弹窗上点确认，这里只能把安装器拉起来。
 */
final class UpdateHelper {

    private static final String API = "https://api.github.com/repos/damonuse/XiyuChat/releases/latest";
    private static final String[] MIRRORS = {
            "https://gh-proxy.com/", "https://ghfast.top/", "https://ghproxy.net/", "https://gh-proxy.net/", ""
    };

    private UpdateHelper() {
    }

    static void check(final Activity act) {
        new Thread(() -> {
            try {
                String raw = null;
                Exception last = null;
                for (String m : MIRRORS) {
                    try {
                        raw = fetch(m + API);
                        break;
                    } catch (Exception e) {
                        last = e;
                    }
                }
                if (raw == null) throw last == null ? new Exception("连不上更新服务器") : last;
                JSONObject rel = new JSONObject(raw);
                String tag = rel.optString("tag_name", "");
                String body = rel.optString("body", "");
                JSONArray assets = rel.optJSONArray("assets");
                if (!isNewer(tag, versionName(act))) return;
                String abi = pickAbi();
                JSONObject apk = null;
                if (assets != null) {
                    for (int i = 0; i < assets.length(); i++) {
                        JSONObject a = assets.getJSONObject(i);
                        String n = a.optString("name", "");
                        if (n.contains(abi) && n.endsWith(".apk")) {
                            apk = a;
                            break;
                        }
                    }
                    if (apk == null) {
                        for (int i = 0; i < assets.length(); i++) {
                            JSONObject a = assets.getJSONObject(i);
                            String n = a.optString("name", "");
                            if (n.contains("universal") && n.endsWith(".apk")) {
                                apk = a;
                                break;
                            }
                        }
                    }
                }
                if (apk == null) return;
                final JSONObject asset = apk;
                final String tagF = tag;
                new Handler(Looper.getMainLooper()).post(() -> {
                    String note = body.length() > 200 ? body.substring(0, 200) + "…" : body;
                    new AlertDialog.Builder(act)
                            .setTitle("发现新版本 " + tagF)
                            .setMessage("当前 " + versionName(act) + "\n\n" + note)
                            .setPositiveButton("下载更新", (d, w) -> download(act, asset))
                            .setNegativeButton("以后再说", null)
                            .show();
                });
            } catch (Exception ignored) {
                // 更新检查失败不打扰用户：没网、被限流都算正常
            }
        }).start();
    }

    private static void download(final Activity act, final JSONObject asset) {
        final String name = asset.optString("name");
        final String url = asset.optString("browser_download_url");
        final ProgressDialog pd = new ProgressDialog(act);
        pd.setTitle("正在下载 " + name);
        pd.setProgressStyle(ProgressDialog.STYLE_HORIZONTAL);
        pd.setMax(100);
        pd.setCancelable(false);
        pd.show();
        new Thread(() -> {
            File out = null;
            try {
                byte[] data = null;
                Exception last = null;
                for (String m : MIRRORS) {
                    try {
                        data = fetchBytes(m + url);
                        break;
                    } catch (Exception e) {
                        last = e;
                    }
                }
                if (data == null) throw last == null ? new Exception("下载失败") : last;
                File dir = act.getExternalFilesDir(null);
                if (dir == null) dir = act.getFilesDir();
                out = new File(dir, name);
                try (FileOutputStream fos = new FileOutputStream(out)) {
                    fos.write(data);
                }
                final File apk = out;
                new Handler(Looper.getMainLooper()).post(() -> {
                    pd.dismiss();
                    install(act, apk);
                });
            } catch (Exception e) {
                final String msg = e.getMessage();
                new Handler(Looper.getMainLooper()).post(() -> {
                    pd.dismiss();
                    Toast.makeText(act, "下载失败：" + msg, Toast.LENGTH_LONG).show();
                });
            }
        }).start();
    }

    private static void install(Activity act, File apk) {
        if (Build.VERSION.SDK_INT >= 26 && !act.getPackageManager().canRequestPackageInstalls()) {
            Toast.makeText(act, "请允许本应用安装未知来源应用后，再点一次更新", Toast.LENGTH_LONG).show();
            Intent s = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:" + act.getPackageName()));
            act.startActivity(s);
            return;
        }
        Uri uri = FileProvider.getUriForFile(act, act.getPackageName() + ".fileprovider", apk);
        Intent i = new Intent(Intent.ACTION_VIEW);
        i.setDataAndType(uri, "application/vnd.android.package-archive");
        i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
        act.startActivity(i);
    }

    private static String fetch(String url) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(15000);
        c.setReadTimeout(20000);
        c.setRequestProperty("User-Agent", "XiyuChat-Android");
        c.setRequestProperty("Accept", "application/vnd.github+json");
        try (InputStream in = c.getInputStream()) {
            java.io.ByteArrayOutputStream bos = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
            return new String(bos.toByteArray(), "UTF-8");
        } finally {
            c.disconnect();
        }
    }

    private static byte[] fetchBytes(String url) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(15000);
        c.setReadTimeout(60000);
        c.setRequestProperty("User-Agent", "XiyuChat-Android");
        c.setInstanceFollowRedirects(true);
        try (InputStream in = c.getInputStream()) {
            java.io.ByteArrayOutputStream bos = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[16384];
            int n;
            while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
            return bos.toByteArray();
        } finally {
            c.disconnect();
        }
    }

    static String versionName(Activity act) {
        try {
            return act.getPackageManager().getPackageInfo(act.getPackageName(), 0).versionName;
        } catch (Exception e) {
            return "1.0.0";
        }
    }

    private static int[] nums(String v) {
        Matcher m = Pattern.compile("\\d+").matcher(v == null ? "" : v);
        int[] out = new int[4];
        int i = 0;
        while (m.find() && i < 4) out[i++] = Integer.parseInt(m.group());
        return out;
    }

    private static boolean isNewer(String remote, String local) {
        int[] a = nums(remote);
        int[] b = nums(local);
        for (int i = 0; i < 4; i++) {
            if (a[i] != b[i]) return a[i] > b[i];
        }
        return false;
    }

    private static String pickAbi() {
        String[] abis = Build.SUPPORTED_ABIS;
        if (abis != null) {
            for (String a : abis) {
                if ("arm64-v8a".equals(a) || "armeabi-v7a".equals(a)
                        || "x86_64".equals(a) || "x86".equals(a)) return a;
            }
        }
        return "arm64-v8a";
    }
}
