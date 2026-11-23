package com.example.garbage.mobile;

import android.Manifest;
import android.app.Activity;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.widget.TextView;

/**
 * 监控节点入口：申请摄像头权限 -> 后台取帧 -> 每 2s 送 /detections。
 * 服务端地址与站点 ID 按需改 BASE_URL / STATION_ID；若服务端开启认证，先 client.login(...)。
 */
public class MainActivity extends Activity {
    private static final int REQ_CAMERA = 1;
    private static final String BASE_URL = "http://192.168.1.20:8020/api/v1";
    private static final String STATION_ID = "ST-A";

    private TextView view;
    private CameraCapture capture;
    private FrameLoop loop;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        view = new TextView(this);
        view.setTextSize(16f);
        view.setText("申请摄像头权限…");
        setContentView(view);

        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            startNode();
        } else {
            requestPermissions(new String[]{Manifest.permission.CAMERA}, REQ_CAMERA);
        }
    }

    @Override
    public void onRequestPermissionsResult(int req, String[] perms, int[] grants) {
        if (req == REQ_CAMERA) {
            if (grants.length > 0 && grants[0] == PackageManager.PERMISSION_GRANTED) {
                startNode();
            } else {
                view.setText("摄像头权限被拒绝，无法取帧");
            }
        }
    }

    private void startNode() {
        new Thread(() -> {
            try {
                HuitongClient client = new HuitongClient(BASE_URL);
                loop = new FrameLoop(client, STATION_ID);
                capture = new CameraCapture(this, jpeg -> loop.onFrame(jpeg));
                capture.start();
                loop.start();
                runOnUiThread(() -> view.setText("监控节点运行中：" + STATION_ID + " 每 2s 送帧"));
            } catch (Exception e) {
                runOnUiThread(() -> view.setText("启动失败：" + e));
            }
        }, "node-start").start();
    }

    @Override
    protected void onDestroy() {
        if (loop != null) loop.stop();
        if (capture != null) capture.stop();
        super.onDestroy();
    }
}
