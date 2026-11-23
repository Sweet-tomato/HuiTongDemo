package com.example.garbage.mobile;

import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.os.Bundle;
import android.widget.TextView;

/** 最小可运行入口：后台初始化模型并跑一帧纯色自检，验证端侧推理链路可用。 */
public class MainActivity extends Activity {
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        TextView view = new TextView(this);
        view.setTextSize(16f);
        view.setText("模型加载中…");
        setContentView(view);

        new Thread(() -> {
            String message;
            try {
                YoloDetector detector = new YoloDetector(this);
                Bitmap probe = Bitmap.createBitmap(640, 480, Bitmap.Config.ARGB_8888);
                probe.eraseColor(Color.rgb(114, 114, 114));  // 与 letterbox 灰边一致
                int count = detector.detect(probe).size();   // 纯色帧应为 0
                message = "模型就绪，纯色自检框数 = " + count;
            } catch (Exception e) {
                message = "初始化失败：" + e;
            }
            final String result = message;
            runOnUiThread(() -> view.setText(result));
        }, "detect-self-test").start();
    }
}
