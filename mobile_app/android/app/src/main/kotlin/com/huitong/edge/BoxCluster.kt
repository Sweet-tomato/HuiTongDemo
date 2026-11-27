package com.huitong.edge

/**
 * 端侧空间聚类，逐行对齐 HuiTongDemo/mobile 的 BoxCluster.java：
 * 桶框(cls=1)与溢出框(cls=2)原样保留，仅散落框(cls=0)参与贪心聚类。
 * 判据边界：IoU > 0.3 或 gap < 0.04 才尝试合并；紧凑比 >= 2.2 或与任一桶框相交即拒绝。
 *
 * 端口要点：Java 版用对象互换做 union，这里保持同样的副作用顺序，
 * 因为 members 与 conf 的传播方向会影响 UI 上「合并了 N 个碎框」的展示。
 */
object BoxCluster {

    class Box(
        @JvmField var x1: Float,
        @JvmField var y1: Float,
        @JvmField var x2: Float,
        @JvmField var y2: Float,
        @JvmField val cls: Int,
        @JvmField val conf: Float,
        @JvmField var members: Int = 1,
    )

    fun postprocess(dets: List<YoloEngine.Detection>): List<Box> {
        val bins = ArrayList<Box>()
        val scatter = ArrayList<Box>()
        val overflow = ArrayList<Box>()
        for (d in dets) {
            val b = Box(d.x1, d.y1, d.x2, d.y2, d.cls, d.conf, d.members)
            when (d.cls) {
                1 -> bins.add(b)
                0 -> scatter.add(b)
                else -> overflow.add(b)
            }
        }
        val out = cluster(scatter, bins)
        out.addAll(bins)
        out.addAll(overflow)
        return out
    }

    // 返回 MutableList：postprocess 要把桶框与溢出框直接追加进来，
    // 返回只读 List 会逼调用方再拷贝一次。
    fun cluster(scatter: List<Box>, barriers: List<Box>): MutableList<Box> =
        cluster(scatter, barriers, 0.04f, 0.3f, 2.2f)

    fun cluster(
        scatter: List<Box>,
        barriers: List<Box>,
        gapThr: Float,
        iouThr: Float,
        compactRatio: Float,
    ): MutableList<Box> {
        val pending = ArrayList(scatter)
        pending.sortByDescending { area(it) }
        val result = ArrayList<Box>(pending.size)
        while (pending.isNotEmpty()) {
            val seed = copy(pending.removeAt(0))
            var merged: Boolean
            do {
                merged = false
                val it = pending.iterator()
                while (it.hasNext()) {
                    val b = it.next()
                    // 两个「远离」判据同时成立才跳过：任一判据命中即尝试合并
                    if (iou(seed, b) <= iouThr && gap(seed, b) >= gapThr) continue
                    val u = union(seed, b)
                    val compact = area(u) / (area(seed) + area(b))
                    if (compact >= compactRatio) continue
                    if (crossesBarrier(u, barriers)) continue
                    seed.x1 = u.x1
                    seed.y1 = u.y1
                    seed.x2 = u.x2
                    seed.y2 = u.y2
                    seed.members += b.members
                    it.remove()
                    merged = true
                }
            } while (merged)
            result.add(seed)
        }
        return result
    }

    private fun copy(b: Box) = Box(b.x1, b.y1, b.x2, b.y2, b.cls, b.conf, b.members)

    private fun area(b: Box): Float =
        (b.x2 - b.x1).coerceAtLeast(0f) * (b.y2 - b.y1).coerceAtLeast(0f)

    private fun union(a: Box, b: Box) = Box(
        minOf(a.x1, b.x1), minOf(a.y1, b.y1),
        maxOf(a.x2, b.x2), maxOf(a.y2, b.y2),
        a.cls, maxOf(a.conf, b.conf), a.members + b.members,
    )

    private fun iou(a: Box, b: Box): Float {
        val iw = (minOf(a.x2, b.x2) - maxOf(a.x1, b.x1)).coerceAtLeast(0f)
        val ih = (minOf(a.y2, b.y2) - maxOf(a.y1, b.y1)).coerceAtLeast(0f)
        val inter = iw * ih
        val total = area(a) + area(b) - inter
        return if (total <= 0f) 0f else inter / total
    }

    /** 归一化最短边到边间距，0.04 约等于 640 图上的 25px。 */
    private fun gap(a: Box, b: Box): Float {
        val dx = maxOf(0f, maxOf(a.x1 - b.x2, b.x1 - a.x2))
        val dy = maxOf(0f, maxOf(a.y1 - b.y2, b.y1 - a.y2))
        return kotlin.math.sqrt(dx * dx + dy * dy)
    }

    /** 合并后的外接框与任一桶框相交（面积 > 0）即拒绝，防止跨桶串联。 */
    private fun crossesBarrier(box: Box, barriers: List<Box>): Boolean {
        for (bar in barriers) {
            val iw = (minOf(box.x2, bar.x2) - maxOf(box.x1, bar.x1)).coerceAtLeast(0f)
            val ih = (minOf(box.y2, bar.y2) - maxOf(box.y1, bar.y1)).coerceAtLeast(0f)
            if (iw * ih > 0f) return true
        }
        return false
    }
}
