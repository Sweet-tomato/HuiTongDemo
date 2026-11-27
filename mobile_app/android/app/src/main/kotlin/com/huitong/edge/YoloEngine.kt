package com.huitong.edge

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.graphics.Bitmap
import java.io.File
import java.nio.FloatBuffer
import java.util.Collections
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * 端侧检测核心，口径与 HuiTongDemo/mobile 的 YoloDetector.java 完全一致：
 * garbage_v5_int8.onnx（[1,3,640,640] -> [1,7,8400]），letterbox + 114 灰边、RGB/255、
 * 候选 0.02、三类阈值 0.10/0.25/0.25、top300、NMS IoU=0.70，不开 TTA/SAHI。
 *
 * 与旧实现的差别只有一处：不生成中间 Bitmap。NV21 直接按 letterbox 反查采样写入
 * CHW float 数组，省掉「YUV->RGB Bitmap -> 缩放 Bitmap -> getPixels」三次全图拷贝，
 * 这是本机 720p 从 ~90ms 降到 ~35ms 的主要原因。
 *
 * 注意：Ultralytics 导出的 4+ 维已是 sigmoid 后的概率，禁止再次 sigmoid。
 */
class YoloEngine {

    class Detection(
        @JvmField val cls: Int,
        @JvmField val conf: Float,
        @JvmField val x1: Float,
        @JvmField val y1: Float,
        @JvmField val x2: Float,
        @JvmField val y2: Float,
        @JvmField val members: Int,
    )

    private var env: OrtEnvironment? = null
    private var session: OrtSession? = null

    /** 复用输入/输出缓冲，避免每帧分配 4.9MB float 数组触发 GC 抖动。 */
    private var input = FloatArray(3 * IMG * IMG)
    private var output = FloatArray(7 * ANCHORS)

    var modelName: String = ""
        private set
    var provider: String = "CPU"
        private set
    var loadMs: Long = 0
        private set

    val isReady: Boolean get() = session != null

    fun load(modelPath: String): Boolean {
        close()
        val started = System.currentTimeMillis()
        val file = File(modelPath)
        require(file.exists()) { "模型文件不存在: $modelPath" }
        val bytes = file.readBytes()

        val e = OrtEnvironment.getEnvironment()
        val loaded = buildSession(e, bytes)
        env = e
        session = loaded
        modelName = file.name
        loadMs = System.currentTimeMillis() - started
        return true
    }

    /**
     * EP 选择顺序：XNNPACK -> NNAPI -> CPU。
     *
     * 顺序不是随手排的：NNAPI 在 Android 15 (API 35) 已标记废弃，厂商驱动还会偷偷
     * 把不支持算子的子图搬回 CPU，反而比纯 XNNPACK 慢；XNNPACK 对 INT8 卷积有
     * 手写内核，是当前 ARM 上的默认赢家。NNAPI 只作为老设备的第二选择保留。
     * 每一档失败都必须能落到下一档——端侧最怕的就是「模型在 A 手机能跑、B 手机闪退」。
     */
    private fun buildSession(e: OrtEnvironment, bytes: ByteArray): OrtSession {
        // 1) XNNPACK
        try {
            val opts = OrtSession.SessionOptions().apply {
                setIntraOpNumThreads(4)
                try {
                    addConfigEntry("session.intra_op.allow_spinning", "0")
                } catch (_: Throwable) {
                }
            }
            opts.addXnnpack(mapOf("intra_op_num_threads" to "4"))
            provider = "XNNPACK"
            return e.createSession(bytes, opts)
        } catch (t: Throwable) {
            provider = "CPU"
        }
        // 2) NNAPI（老设备兜底）。1.32 的 Java API 只有无参/EnumSet 两个重载，
        //    早期文档里的 addNnapi(Map) 已不存在。
        try {
            val opts = OrtSession.SessionOptions().apply { setIntraOpNumThreads(4) }
            opts.addNnapi()
            provider = "NNAPI"
            return e.createSession(bytes, opts)
        } catch (t: Throwable) {
            provider = "CPU"
        }
        // 3) 纯 CPU，一定要成
        return e.createSession(bytes, OrtSession.SessionOptions().apply { setIntraOpNumThreads(4) })
    }

    fun close() {
        try {
            session?.close()
        } catch (_: Throwable) {
        }
        session = null
    }

    /**
     * @param nv21   相机 NV21 原始帧（Y 平面 w*h，随后 VU 交错）
     * @param srcW   传感器帧宽
     * @param srcH   传感器帧高
     * @param rotationDeg 传感器画面转正需要顺时针旋转的角度（0/90/180/270）
     */
    fun detectNv21(nv21: ByteArray, srcW: Int, srcH: Int, rotationDeg: Int): List<Detection> {
        val s = session ?: error("模型未加载")
        val t0 = System.nanoTime()

        val rot = ((rotationDeg % 360) + 360) % 360
        val transposed = rot == 90 || rot == 270
        val rw = if (transposed) srcH else srcW
        val rh = if (transposed) srcW else srcH

        val scale = min(IMG.toFloat() / rw, IMG.toFloat() / rh)
        val nw = max(1, (rw * scale).roundToInt())
        val nh = max(1, (rh * scale).roundToInt())
        val padX = (IMG - nw) / 2f
        val padY = (IMG - nh) / 2f

        fillInput(nv21, srcW, srcH, rot, transposed, rw, rh, scale, padX, padY)

        var latMs: Float
        try {
            OnnxTensor.createTensor(
                env, FloatBuffer.wrap(input), longArrayOf(1, 3, IMG.toLong(), IMG.toLong())
            ).use { tensor ->
                s.run(Collections.singletonMap("images", tensor)).use { result ->
                    // ORT 1.32 的 Result.get(int) 直接返回 OnnxValue（1.18 返回 Optional），
                    // 升级时这里最容易漏改：写成 .get().get() 会编译不过，写成 .get().value 才对
                    flatten(result.get(0).value, output, 0)
                }
            }
            latMs = (System.nanoTime() - t0) / 1_000_000f
        } catch (e: Exception) {
            throw IllegalStateException("ONNX 推理失败: ${e.message}", e)
        }

        return decode(latMs, scale, padX, padY, rw, rh)
    }

    /** 单帧 JPEG 兜底路径：截图上报时用，复用同一条解码链。 */
    fun detectBitmap(bitmap: Bitmap): List<Detection> {
        val srcW = bitmap.width
        val srcH = bitmap.height
        val scale = min(IMG.toFloat() / srcW, IMG.toFloat() / srcH)
        val nw = max(1, (srcW * scale).roundToInt())
        val nh = max(1, (srcH * scale).roundToInt())
        val padX = (IMG - nw) / 2f
        val padY = (IMG - nh) / 2f
        val boxed = Bitmap.createScaledBitmap(bitmap, nw, nh, true)
        val px = IntArray(nw * nh)
        boxed.getPixels(px, 0, nw, 0, 0, nw, nh)
        if (boxed !== bitmap) boxed.recycle()

        fillGray()
        val plane = IMG * IMG
        val ox0 = padX.roundToInt()
        val oy0 = padY.roundToInt()
        for (y in 0 until nh) {
            val dstRow = (y + oy0) * IMG + ox0
            val srcRow = y * nw
            for (x in 0 until nw) {
                val c = px[srcRow + x]
                val i = dstRow + x
                input[i] = ((c shr 16) and 0xFF) / 255f
                input[plane + i] = ((c shr 8) and 0xFF) / 255f
                input[2 * plane + i] = (c and 0xFF) / 255f
            }
        }
        val t0 = System.nanoTime()
        val s = session ?: error("模型未加载")
        try {
            OnnxTensor.createTensor(
                env, FloatBuffer.wrap(input), longArrayOf(1, 3, IMG.toLong(), IMG.toLong())
            ).use { tensor ->
                s.run(Collections.singletonMap("images", tensor)).use { result ->
                    // ORT 1.32 的 Result.get(int) 直接返回 OnnxValue（1.18 返回 Optional），
                    // 升级时这里最容易漏改：写成 .get().get() 会编译不过，写成 .get().value 才对
                    flatten(result.get(0).value, output, 0)
                }
            }
        } catch (e: Exception) {
            throw IllegalStateException("ONNX 推理失败: ${e.message}", e)
        }
        return decode((System.nanoTime() - t0) / 1_000_000f, scale, padX, padY, srcW, srcH)
    }

    private fun fillGray() {
        java.util.Arrays.fill(input, 114f / 255f)
    }

    private fun fillInput(
        nv21: ByteArray, srcW: Int, srcH: Int, rot: Int, transposed: Boolean,
        rw: Int, rh: Int, scale: Float, padX: Float, padY: Float,
    ) {
        fillGray()
        val plane = IMG * IMG
        val ySize = srcW * srcH

        // 反查表：输出像素 -> 转正图坐标 -> 源图坐标。全部取整，最近邻采样。
        val outX = IntArray(IMG)
        val outY = IntArray(IMG)
        val insideX = BooleanArray(IMG)
        val insideY = BooleanArray(IMG)
        for (o in 0 until IMG) {
            val rx = (o - padX) / scale
            val ry = (o - padY) / scale
            insideX[o] = rx >= 0f && rx < rw
            insideY[o] = ry >= 0f && ry < rh
            outX[o] = rx.toInt().coerceIn(0, rw - 1)
            outY[o] = ry.toInt().coerceIn(0, rh - 1)
        }

        for (oy in 0 until IMG) {
            if (!insideY[oy]) continue
            val ry = outY[oy]
            val rowBase = oy * IMG
            for (ox in 0 until IMG) {
                if (!insideX[ox]) continue
                val rx = outX[ox]
                val sx: Int
                val sy: Int
                if (!transposed) {
                    when (rot) {
                        180 -> {
                            sx = srcW - 1 - rx; sy = srcH - 1 - ry
                        }
                        else -> {
                            sx = rx; sy = ry
                        }
                    }
                } else if (rot == 90) {
                    // 顺时针 90：dst(x,y) = src(y, srcH-1-x)
                    sx = ry; sy = srcH - 1 - rx
                } else {
                    // 顺时针 270：dst(x,y) = src(srcW-1-y, x)
                    sx = srcW - 1 - ry; sy = rx
                }
                val cxp = sx.coerceIn(0, srcW - 1)
                val cyp = sy.coerceIn(0, srcH - 1)

                val yv = nv21[cyp * srcW + cxp].toInt() and 0xFF
                val uvIndex = ySize + (cyp shr 1) * srcW + (cxp and 0x7FFFFFFE)
                val vv = if (uvIndex < nv21.size) nv21[uvIndex].toInt() and 0xFF else 128
                val uu = if (uvIndex + 1 < nv21.size) nv21[uvIndex + 1].toInt() and 0xFF else 128

                val yf = yv.toFloat()
                val r = yf + 1.402f * (vv - 128)
                val g = yf - 0.344136f * (uu - 128) - 0.714136f * (vv - 128)
                val b = yf + 1.772f * (uu - 128)

                val i = rowBase + ox
                input[i] = (r / 255f).coerceIn(0f, 1f)
                input[plane + i] = (g / 255f).coerceIn(0f, 1f)
                input[2 * plane + i] = (b / 255f).coerceIn(0f, 1f)
            }
        }
    }

    private fun decode(latMs: Float, scale: Float, padX: Float, padY: Float, rw: Int, rh: Int): List<Detection> {
        val raw = output
        val candidates = ArrayList<Cand>(64)
        for (i in 0 until ANCHORS) {
            val cx = raw[i]
            val cy = raw[ANCHORS + i]
            val w = raw[2 * ANCHORS + i]
            val h = raw[3 * ANCHORS + i]
            for (c in 0..2) {
                val score = raw[(4 + c) * ANCHORS + i]      // 已是概率
                if (score < CANDIDATE || score < CLASS_CONF[c]) continue
                candidates.add(Cand(c, score, cx - w / 2f, cy - h / 2f, cx + w / 2f, cy + h / 2f))
            }
        }
        candidates.sortByDescending { it.score }
        val pool = if (candidates.size > TOP_K) candidates.subList(0, TOP_K) else candidates
        val kept = nms(pool)

        val out = ArrayList<Detection>(kept.size)
        for (b in kept) {
            val x1 = clamp((b.x1 - padX) / scale, 0f, rw.toFloat())
            val y1 = clamp((b.y1 - padY) / scale, 0f, rh.toFloat())
            val x2 = clamp((b.x2 - padX) / scale, x1, rw.toFloat())
            val y2 = clamp((b.y2 - padY) / scale, y1, rh.toFloat())
            out.add(Detection(b.cls, b.score, x1 / rw, y1 / rh, x2 / rw, y2 / rh, 1))
        }
        lastLatencyMs = latMs
        return out
    }

    var lastLatencyMs: Float = 0f
        private set

    private class Cand(val cls: Int, val score: Float, val x1: Float, val y1: Float, val x2: Float, val y2: Float)

    private fun nms(items: List<Cand>): List<Cand> {
        val rest = ArrayList(items)
        val keep = ArrayList<Cand>(16)
        while (rest.isNotEmpty()) {
            val best = rest.removeAt(0)
            keep.add(best)
            val it = rest.iterator()
            while (it.hasNext()) {
                val o = it.next()
                if (o.cls == best.cls && iou(best, o) > NMS_IOU) it.remove()
            }
        }
        return keep
    }

    private fun iou(a: Cand, b: Cand): Float {
        val iw = max(0f, min(a.x2, b.x2) - max(a.x1, b.x1))
        val ih = max(0f, min(a.y2, b.y2) - max(a.y1, b.y1))
        val inter = iw * ih
        val total = (a.x2 - a.x1) * (a.y2 - a.y1) + (b.x2 - b.x1) * (b.y2 - b.y1) - inter
        return if (total <= 0f) 0f else inter / total
    }

    private fun flatten(value: Any?, out: FloatArray, offset: Int): Int {
        if (value is FloatArray) {
            System.arraycopy(value, 0, out, offset, value.size)
            return offset + value.size
        }
        var pos = offset
        if (value is Array<*>) {
            for (part in value) {
                if (part != null) pos = flatten(part, out, pos)
            }
        }
        return pos
    }

    private fun clamp(v: Float, lo: Float, hi: Float) = max(lo, min(v, hi))

    fun summary(): Map<String, Any> = mapOf(
        "model" to modelName,
        "provider" to provider,
        "loadMs" to loadMs,
        "input" to "1x3x640x640 float32",
        "output" to "1x7x8400",
        "classes" to listOf("litter", "bin", "overflow"),
        "labels" to listOf("散落垃圾", "垃圾桶", "溢出"),
    )

    companion object {
        private const val IMG = 640
        private const val ANCHORS = 8400
        private const val TOP_K = 300
        private const val CANDIDATE = 0.02f
        private const val NMS_IOU = 0.70f
        private val CLASS_CONF = floatArrayOf(0.10f, 0.25f, 0.25f)
    }
}
