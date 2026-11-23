package com.example.garbage.mobile;

import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;

/**
 * 手机部署说明.md §5 的端侧空间聚类（ONNX 转换不会带上它）。
 * 桶框(cls=1)与溢出框(cls=2)原样保留；仅散落框(cls=0)参与贪心聚类。
 * 判据边界：IoU > 0.3、gap < 0.04、外接框/面积和 < 2.2、与桶框相交即拒绝。
 */
public final class BoxCluster {
    public static final class Box {
        public float x1, y1, x2, y2;
        public final int cls;
        public final float conf;
        public int members = 1;

        Box(float x1, float y1, float x2, float y2, int cls, float conf) {
            this.x1 = x1;
            this.y1 = y1;
            this.x2 = x2;
            this.y2 = y2;
            this.cls = cls;
            this.conf = conf;
        }
    }

    private BoxCluster() {
    }

    public static List<Box> postprocess(List<YoloDetector.Detection> dets) {
        List<Box> bins = new ArrayList<>();
        List<Box> scatter = new ArrayList<>();
        List<Box> overflow = new ArrayList<>();
        for (YoloDetector.Detection d : dets) {
            Box b = new Box(d.norm[0], d.norm[1], d.norm[2], d.norm[3], d.cls, d.conf);
            if (b.cls == 1) bins.add(b);
            else if (b.cls == 0) scatter.add(b);
            else if (b.cls == 2) overflow.add(b);
        }
        List<Box> out = cluster(scatter, bins);
        out.addAll(bins);
        out.addAll(overflow);
        return out;
    }

    public static List<Box> cluster(List<Box> scatter, List<Box> barriers) {
        return cluster(scatter, barriers, 0.04f, 0.3f, 2.2f);
    }

    public static List<Box> cluster(List<Box> scatter, List<Box> barriers,
                                    float gapThr, float iouThr, float compactRatio) {
        List<Box> pending = new ArrayList<>(scatter);
        pending.sort((a, b) -> Float.compare(area(b), area(a)));  // 面积从大到小
        List<Box> result = new ArrayList<>();
        while (!pending.isEmpty()) {
            Box seed = copy(pending.remove(0));
            boolean merged;
            do {
                merged = false;
                Iterator<Box> it = pending.iterator();
                while (it.hasNext()) {
                    Box b = it.next();
                    if (iou(seed, b) <= iouThr && gap(seed, b) >= gapThr) continue;
                    Box union = union(seed, b);
                    float compact = area(union) / (area(seed) + area(b));
                    if (compact >= compactRatio || crossesBarrier(union, barriers)) continue;
                    seed.x1 = union.x1;
                    seed.y1 = union.y1;
                    seed.x2 = union.x2;
                    seed.y2 = union.y2;
                    seed.members++;
                    it.remove();
                    merged = true;
                }
            } while (merged);
            result.add(seed);
        }
        return result;
    }

    private static Box copy(Box b) {
        Box out = new Box(b.x1, b.y1, b.x2, b.y2, b.cls, b.conf);
        out.members = b.members;
        return out;
    }

    private static float area(Box b) {
        return Math.max(0f, b.x2 - b.x1) * Math.max(0f, b.y2 - b.y1);
    }

    private static Box union(Box a, Box b) {
        return new Box(Math.min(a.x1, b.x1), Math.min(a.y1, b.y1),
                Math.max(a.x2, b.x2), Math.max(a.y2, b.y2), a.cls, Math.max(a.conf, b.conf));
    }

    private static float iou(Box a, Box b) {
        float iw = Math.max(0f, Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1));
        float ih = Math.max(0f, Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1));
        float inter = iw * ih;
        float total = area(a) + area(b) - inter;
        return total <= 0f ? 0f : inter / total;
    }

    /** 归一化后的最短边到边间距，0.04 约等于 640 图上的 25px。 */
    private static float gap(Box a, Box b) {
        float dx = Math.max(0f, Math.max(a.x1 - b.x2, b.x1 - a.x2));
        float dy = Math.max(0f, Math.max(a.y1 - b.y2, b.y1 - a.y2));
        return (float) Math.sqrt(dx * dx + dy * dy);
    }

    /** 合并后的外接框与任一桶框相交（面积 > 0）即拒绝，防止跨桶串联。 */
    private static boolean crossesBarrier(Box box, List<Box> barriers) {
        for (Box bar : barriers) {
            float iw = Math.max(0f, Math.min(box.x2, bar.x2) - Math.max(box.x1, bar.x1));
            float ih = Math.max(0f, Math.min(box.y2, bar.y2) - Math.max(box.y1, bar.y1));
            if (iw * ih > 0f) return true;
        }
        return false;
    }
}
