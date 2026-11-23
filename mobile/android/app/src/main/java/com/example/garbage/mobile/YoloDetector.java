package com.example.garbage.mobile;

import ai.onnxruntime.OnnxTensor;
import ai.onnxruntime.OrtEnvironment;
import ai.onnxruntime.OrtSession;
import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.FloatBuffer;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Iterator;
import java.util.List;

/**
 * 端侧检测核心：garbage_v5_int8.onnx（[1,3,640,640] -> [1,7,8400]）。
 * 口径来自 手机部署说明.md §3/§4：letterbox、RGB/255、候选 0.02、
 * 三类阈值 0.10/0.25/0.25、top300、NMS IoU=0.70，不开 TTA/SAHI。
 * 注意：Ultralytics 导出的 4+ 维已是 sigmoid 后的概率，禁止再次 sigmoid。
 * 依赖：ai.onnxruntime:onnxruntime-android:1.18.0；模型放 app/src/main/assets/。
 */
public final class YoloDetector {
    public static final class Detection {
        public final int cls;          // 0 散落 / 1 桶 / 2 溢出
        public final float conf;
        public final float[] norm;     // 原图归一化 xyxy，供 BoxCluster 使用
        public final int[] pixel;      // 原图像素 xyxy，供 UI 画框

        Detection(int cls, float conf, float[] norm, int[] pixel) {
            this.cls = cls;
            this.conf = conf;
            this.norm = norm;
            this.pixel = pixel;
        }
    }

    private static final class Cand {
        final int cls;
        final float score;
        final float x1, y1, x2, y2;

        Cand(int cls, float score, float x1, float y1, float x2, float y2) {
            this.cls = cls;
            this.score = score;
            this.x1 = x1;
            this.y1 = y1;
            this.x2 = x2;
            this.y2 = y2;
        }
    }

    private static final int IMG = 640;
    private static final int ANCHORS = 8400;
    private static final int TOP_K = 300;
    private static final float CANDIDATE = 0.02f;
    private static final float NMS_IOU = 0.70f;
    private static final float[] CLASS_CONF = {0.10f, 0.25f, 0.25f};

    private final OrtEnvironment env = OrtEnvironment.getEnvironment();
    private final OrtSession session;

    public YoloDetector(Context context) {
        this(context, "garbage_v5_int8.onnx");
    }

    public YoloDetector(Context context, String modelName) {
        OrtSession loaded;
        try {
            byte[] model;
            try (InputStream in = context.getAssets().open(modelName)) {
                model = readAll(in);
            }
            OrtSession.SessionOptions opts = new OrtSession.SessionOptions();
            opts.setNumThreads(4);
            try {
                // INT8 优先走 NNAPI；不支持的算子由 ORT 自动回落 CPU
                opts.addExecutionProvider("NNAPI", Collections.singletonMap("PRIORITY", "HIGH_SPEED"));
            } catch (Exception ignored) {
                // 设备无 NNAPI 时用默认 CPU 配置
            }
            try {
                loaded = env.createSession(model, opts);
            } catch (Exception ignored) {
                loaded = env.createSession(model, new OrtSession.SessionOptions());
            }
        } catch (Exception e) {
            throw new IllegalStateException("加载 ONNX 模型失败: " + modelName, e);
        }
        session = loaded;
    }

    public List<Detection> detect(Bitmap src) {
        int sw = src.getWidth();
        int sh = src.getHeight();

        // 1. letterbox：等比缩放 + 114 灰边，不拉伸
        float scale = Math.min((float) IMG / sw, (float) IMG / sh);
        int nw = Math.max(1, Math.round(sw * scale));
        int nh = Math.max(1, Math.round(sh * scale));
        float padX = (IMG - nw) / 2f;
        float padY = (IMG - nh) / 2f;
        Bitmap boxed = Bitmap.createBitmap(IMG, IMG, Bitmap.Config.ARGB_8888);
        Bitmap scaled = Bitmap.createScaledBitmap(src, nw, nh, true);
        Canvas canvas = new Canvas(boxed);
        canvas.drawColor(Color.rgb(114, 114, 114));
        canvas.drawBitmap(scaled, padX, padY, null);
        int[] px = new int[IMG * IMG];
        boxed.getPixels(px, 0, IMG, 0, 0, IMG, IMG);
        scaled.recycle();
        boxed.recycle();

        // 2. RGB uint8 -> /255 -> CHW
        float[] input = new float[3 * IMG * IMG];
        int plane = IMG * IMG;
        for (int i = 0; i < plane; i++) {
            int c = px[i];
            input[i] = ((c >> 16) & 0xFF) / 255f;
            input[plane + i] = ((c >> 8) & 0xFF) / 255f;
            input[2 * plane + i] = (c & 0xFF) / 255f;
        }

        // 3. 推理；ORT Java 1.18 的 Result.get(i) 返回 Optional，value 可能是嵌套数组
        float[] raw = new float[7 * ANCHORS];
        try (OnnxTensor tensor = OnnxTensor.createTensor(
                env, FloatBuffer.wrap(input), new long[]{1, 3, IMG, IMG});
             OrtSession.Result result = session.run(Collections.singletonMap("images", tensor))) {
            flatten(result.get(0).get().getValue(), raw, 0);
        } catch (Exception e) {
            throw new IllegalStateException("ONNX 推理失败", e);
        }

        // 4. 解码：先低置信取候选，按类别阈值过滤，top300 后 NMS
        List<Cand> candidates = new ArrayList<>();
        for (int i = 0; i < ANCHORS; i++) {
            float cx = raw[i];
            float cy = raw[ANCHORS + i];
            float w = raw[2 * ANCHORS + i];
            float h = raw[3 * ANCHORS + i];
            for (int c = 0; c < 3; c++) {
                float score = raw[(4 + c) * ANCHORS + i];  // 已是概率
                if (score < CANDIDATE || score < CLASS_CONF[c]) continue;
                candidates.add(new Cand(c, score, cx - w / 2f, cy - h / 2f, cx + w / 2f, cy + h / 2f));
            }
        }
        candidates.sort((a, b) -> Float.compare(b.score, a.score));
        if (candidates.size() > TOP_K) {
            candidates = new ArrayList<>(candidates.subList(0, TOP_K));
        }
        List<Cand> kept = nms(candidates);

        // 5. 反算 letterbox -> 原图并裁边；orig_shape 是 (H, W)
        List<Detection> out = new ArrayList<>(kept.size());
        for (Cand b : kept) {
            float x1 = clamp((b.x1 - padX) / scale, 0f, sw);
            float y1 = clamp((b.y1 - padY) / scale, 0f, sh);
            float x2 = clamp((b.x2 - padX) / scale, x1, sw);
            float y2 = clamp((b.y2 - padY) / scale, y1, sh);
            out.add(new Detection(b.cls, b.score,
                    new float[]{x1 / sw, y1 / sh, x2 / sw, y2 / sh},
                    new int[]{(int) x1, (int) y1, (int) x2, (int) y2}));
        }
        return out;
    }

    private static List<Cand> nms(List<Cand> items) {
        List<Cand> rest = new ArrayList<>(items);
        List<Cand> keep = new ArrayList<>();
        while (!rest.isEmpty()) {
            Cand best = rest.remove(0);
            keep.add(best);
            Iterator<Cand> it = rest.iterator();
            while (it.hasNext()) {
                Cand other = it.next();
                if (other.cls == best.cls && iou(best, other) > NMS_IOU) {
                    it.remove();
                }
            }
        }
        return keep;
    }

    private static float iou(Cand a, Cand b) {
        float iw = Math.max(0f, Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1));
        float ih = Math.max(0f, Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1));
        float inter = iw * ih;
        float total = (a.x2 - a.x1) * (a.y2 - a.y1) + (b.x2 - b.x1) * (b.y2 - b.y1) - inter;
        return total <= 0f ? 0f : inter / total;
    }

    private static int flatten(Object value, float[] out, int offset) {
        if (value instanceof float[]) {
            float[] src = (float[]) value;
            System.arraycopy(src, 0, out, offset, src.length);
            return offset + src.length;
        }
        int pos = offset;
        for (Object part : (Object[]) value) {
            if (part != null) pos = flatten(part, out, pos);
        }
        return pos;
    }

    private static float clamp(float v, float lo, float hi) {
        return Math.max(lo, Math.min(v, hi));
    }

    private static byte[] readAll(InputStream in) throws Exception {
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        byte[] chunk = new byte[8192];
        int n;
        while ((n = in.read(chunk)) != -1) {
            buffer.write(chunk, 0, n);
        }
        return buffer.toByteArray();
    }
}
