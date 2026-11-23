package com.example.garbage.mobile;

import android.util.Base64;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;

/**
 * HuiTongDemo 的最小移动端客户端（README §4.1/§4.3/§4.7 用到四条接口）。
 * 只负责上传画面与处置闭环；规则、研判、工单状态机仍在服务端，端上不重复实现。
 * 需要 INTERNET 权限；明文 HTTP 需 android:usesCleartextTraffic="true" 或换 HTTPS。
 */
public final class HuitongClient {
    private final String baseUrl;   // 例：http://192.168.1.20:8020/api/v1
    private String token;

    public HuitongClient(String baseUrl) {
        this.baseUrl = baseUrl;
    }

    /** fastapi-users 表单登录：username 传邮箱，成功后自动带 Token；失败抛异常。 */
    public void login(String email, String password) throws Exception {
        String form = "username=" + URLEncoder.encode(email, "UTF-8")
                + "&password=" + URLEncoder.encode(password, "UTF-8");
        HttpURLConnection conn = (HttpURLConnection) new URL(baseUrl + "/auth/jwt/login").openConnection();
        try {
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(5_000);
            conn.setReadTimeout(10_000);
            conn.setRequestProperty("Content-Type", "application/x-www-form-urlencoded");
            conn.setDoOutput(true);
            try (OutputStream out = conn.getOutputStream()) {
                out.write(form.getBytes(StandardCharsets.UTF_8));
            }
            int code = conn.getResponseCode();
            InputStream stream = (code >= 200 && code <= 299) ? conn.getInputStream() : conn.getErrorStream();
            String text = read(stream);
            if (code < 200 || code > 299) {
                throw new IllegalStateException("登录失败 HTTP " + code + ": " + text);
            }
            String accessToken = new JSONObject(text).optString("access_token", "");
            if (accessToken.isEmpty()) {
                throw new IllegalStateException("登录响应缺少 access_token");
            }
            token = accessToken;  // 后续请求自动带 Bearer
        } finally {
            conn.disconnect();
        }
    }

    private static String read(InputStream stream) throws Exception {
        if (stream == null) return "";
        try {
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = stream.read(buf)) != -1) {
                bos.write(buf, 0, n);
            }
            return new String(bos.toByteArray(), StandardCharsets.UTF_8);
        } finally {
            stream.close();
        }
    }

    /** 送帧：与 /detections 对齐，image_base64 支持 Data URL。 */
    public JSONObject sendFrame(String stationId, byte[] jpeg) throws Exception {
        return sendFrame(stationId, jpeg, null);
    }

    public JSONObject sendFrame(String stationId, byte[] jpeg, Float fillRatio) throws Exception {
        return sendFrame(stationId, jpeg, fillRatio, "day");
    }

    /** 带昼夜 phase 的送帧：监控节点循环按小时传 day/night，对齐 sim.py。 */
    public JSONObject sendFrame(String stationId, byte[] jpeg, Float fillRatio, String phase) throws Exception {
        JSONObject body = new JSONObject();
        body.put("station_id", stationId);
        body.put("image_base64", dataUrl(jpeg));
        body.put("phase", phase == null ? "day" : phase);
        if (fillRatio != null) body.put("fill_ratio", fillRatio.doubleValue());
        return request("POST", "/detections", body);
    }

    public JSONObject tasks() throws Exception {
        return tasks("cleaner");
    }

    public JSONObject tasks(String role) throws Exception {
        return request("GET", "/tasks?role=" + role, null);
    }

    public JSONObject ack(String caseId, String operator) throws Exception {
        JSONObject body = new JSONObject();
        if (operator != null) body.put("operator", operator);
        return request("POST", "/cases/" + caseId + "/ack", body);
    }

    /** 拍照回传 + 自动核销；服务端 > 8,000,000 字符返回 413，端上先拦住。 */
    public JSONObject handle(String caseId, byte[] jpeg, String note) throws Exception {
        String photo = dataUrl(jpeg);
        if (photo.length() > 8_000_000) {
            throw new IllegalArgumentException("照片过大，请压缩后重传");
        }
        JSONObject body = new JSONObject();
        body.put("photo_base64", photo);
        if (note != null) body.put("note", note);
        return request("POST", "/cases/" + caseId + "/handle", body);
    }

    private static String dataUrl(byte[] bytes) {
        return "data:image/jpeg;base64," + Base64.encodeToString(bytes, Base64.NO_WRAP);
    }

    private JSONObject request(String method, String path, JSONObject body) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(baseUrl + path).openConnection();
        try {
            conn.setRequestMethod(method);
            conn.setConnectTimeout(5_000);
            conn.setReadTimeout(10_000);
            conn.setRequestProperty("Content-Type", "application/json");
            if (token != null) conn.setRequestProperty("Authorization", "Bearer " + token);
            if (body != null) {
                conn.setDoOutput(true);
                try (OutputStream out = conn.getOutputStream()) {
                    out.write(body.toString().getBytes(StandardCharsets.UTF_8));
                }
            }
            int code = conn.getResponseCode();
            InputStream stream = (code >= 200 && code <= 299) ? conn.getInputStream() : conn.getErrorStream();
            String text = read(stream);  // 错误响应可能没有 body

            if (code < 200 || code > 299) {
                String detail = text;
                try {
                    detail = new JSONObject(text).optString("detail", text);
                } catch (Exception ignored) {
                    // 非 JSON 错误体原样返回
                }
                throw new IllegalStateException("HTTP " + code + ": " + detail);
            }
            return new JSONObject(text);
        } finally {
            conn.disconnect();
        }
    }
}
