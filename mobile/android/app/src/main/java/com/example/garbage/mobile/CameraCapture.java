package com.example.garbage.mobile;

import android.content.Context;
import android.graphics.ImageFormat;
import android.hardware.camera2.CameraCaptureSession;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraDevice;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.CaptureRequest;
import android.media.Image;
import android.media.ImageReader;
import android.os.Handler;
import android.os.HandlerThread;
import android.view.Surface;

import java.nio.ByteBuffer;
import java.util.Collections;

/**
 * 最小 Camera2 取帧器：后置摄像头 -> JPEG byte[]，不做屏幕预览，供监控节点后台送帧。
 * 权限：需 CAMERA（调用方负责动态申请）；无相机或被占用时 start() 会回调失败。
 * 边界：ImageReader 只留最新 2 帧，acquireLatestImage 丢弃积压，避免内存堆积。
 */
public final class CameraCapture {
    /** 回调运行在相机后台线程，不要在此做耗时网络操作。 */
    public interface FrameCallback {
        void onFrame(byte[] jpeg);
    }

    private static final int WIDTH = 640;
    private static final int HEIGHT = 480;
    private static final int MAX_IMAGES = 2;
    private static final int JPEG_QUALITY = 70;

    private final Context ctx;
    private final FrameCallback callback;
    private CameraManager manager;
    private CameraDevice device;
    private CameraCaptureSession session;
    private ImageReader reader;
    private HandlerThread thread;
    private Handler handler;

    public CameraCapture(Context ctx, FrameCallback callback) {
        this.ctx = ctx;
        this.callback = callback;
    }

    public void start() throws Exception {
        manager = (CameraManager) ctx.getSystemService(Context.CAMERA_SERVICE);
        if (manager == null) throw new IllegalStateException("无 CameraManager");
        String id = backCameraId(manager);
        if (id == null) throw new IllegalStateException("无可用摄像头");

        thread = new HandlerThread("cam-capture");
        thread.start();
        handler = new Handler(thread.getLooper());

        reader = ImageReader.newInstance(WIDTH, HEIGHT, ImageFormat.JPEG, MAX_IMAGES);
        reader.setOnImageAvailableListener(r -> {
            Image image = r.acquireLatestImage();  // 取最新、丢积压
            if (image == null) return;
            try {
                ByteBuffer buffer = image.getPlanes()[0].getBuffer();
                byte[] jpeg = new byte[buffer.remaining()];
                buffer.get(jpeg);
                callback.onFrame(jpeg);
            } finally {
                image.close();
            }
        }, handler);

        manager.openCamera(id, new CameraDevice.StateCallback() {
            @Override
            public void onOpened(CameraDevice camera) {
                device = camera;
                try {
                    Surface surface = reader.getSurface();
                    CaptureRequest.Builder builder = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);
                    builder.addTarget(surface);
                    builder.set(CaptureRequest.JPEG_QUALITY, (byte) JPEG_QUALITY);
                    camera.createCaptureSession(Collections.singletonList(surface),
                            new CameraCaptureSession.StateCallback() {
                                @Override
                                public void onConfigured(CameraCaptureSession s) {
                                    session = s;
                                    try {
                                        s.setRepeatingRequest(builder.build(), null, handler);
                                    } catch (Exception ignored) {
                                        stop();
                                    }
                                }

                                @Override
                                public void onConfigureFailed(CameraCaptureSession s) {
                                    stop();
                                }
                            }, handler);
                } catch (Exception ignored) {
                    stop();
                }
            }

            @Override
            public void onDisconnected(CameraDevice camera) {
                camera.close();
                device = null;
            }

            @Override
            public void onError(CameraDevice camera, int error) {
                camera.close();
                device = null;
            }
        }, handler);
    }

    public void stop() {
        try {
            if (session != null) session.close();
        } catch (Exception ignored) {
        }
        try {
            if (device != null) device.close();
        } catch (Exception ignored) {
        }
        if (reader != null) reader.close();
        if (thread != null) thread.quitSafely();
        session = null;
        device = null;
        reader = null;
        thread = null;
        handler = null;
    }

    private static String backCameraId(CameraManager m) throws Exception {
        String[] ids = m.getCameraIdList();
        for (String id : ids) {
            Integer facing = m.getCameraCharacteristics(id).get(CameraCharacteristics.LENS_FACING);
            if (facing != null && facing == CameraCharacteristics.LENS_FACING_BACK) return id;
        }
        return ids.length > 0 ? ids[0] : null;
    }
}
