package com.example.garbage.mobile;

import java.util.Calendar;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/**
 * 监控节点送帧循环：每 periodMs 把最新一帧送 /detections。
 * 与 GitHub sim.StationSimulator.tick 对齐：phase 按小时（6<=hour<19 为 day），默认间隔 2s。
 * 用 scheduleWithFixedDelay（非 fixedRate）天然防堆叠：上一帧上传完才开始下一次计时。
 */
public final class FrameLoop {
    private static final long DEFAULT_PERIOD_MS = 2000L;
    private static final long MIN_PERIOD_MS = 1000L;   // 下限：快于 1s 会打爆服务端

    private final HuitongClient client;
    private final String stationId;
    private final long periodMs;
    private volatile byte[] latest;
    private ScheduledExecutorService scheduler;

    public FrameLoop(HuitongClient client, String stationId) {
        this(client, stationId, DEFAULT_PERIOD_MS);
    }

    public FrameLoop(HuitongClient client, String stationId, long periodMs) {
        this.client = client;
        this.stationId = stationId;
        this.periodMs = Math.max(MIN_PERIOD_MS, periodMs);
    }

    /** 相机回调调用：只保留最新一帧。 */
    public void onFrame(byte[] jpeg) {
        latest = jpeg;
    }

    public void start() {
        if (scheduler != null) return;
        scheduler = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "frame-loop");
            t.setDaemon(true);
            return t;
        });
        scheduler.scheduleWithFixedDelay(() -> tick(), 0, periodMs, TimeUnit.MILLISECONDS);
    }

    public void stop() {
        if (scheduler != null) scheduler.shutdownNow();
        scheduler = null;
        latest = null;
    }

    private void tick() {
        byte[] frame = latest;
        latest = null;                 // 取走，避免同一帧重复上传
        if (frame == null) return;     // 相机还没出帧，跳过本轮
        try {
            client.sendFrame(stationId, frame, null, phase());
        } catch (Exception ignored) {
            // 网络异常不影响下一帧
        }
    }

    /** 与 sim.py 一致：6:00–18:59 为 day，其余 night。 */
    static String phase() {
        int hour = Calendar.getInstance().get(Calendar.HOUR_OF_DAY);
        return (hour >= 6 && hour < 19) ? "day" : "night";
    }
}
