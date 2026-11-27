package com.huitong.edge

import android.os.Handler
import android.os.Looper
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Flutter <-> 端侧引擎的桥。
 *
 * 三个设计约束：
 * 1. 推理跑在单线程 executor 上，绝不在平台主线程做（否则掉帧到个位数）。
 * 2. 上一帧未回就丢弃新帧（AtomicBoolean 门闩）：实时预览要的是「最新一帧」，
 *    排队的旧帧只会让叠框滞后于画面，比丢帧更难用。
 * 3. 单帧结果以 Map 回传，字段与 Dart 侧 EdgeDetection.fromMap 一一对应。
 */
class MainActivity : FlutterActivity() {

    private val channelName = "huitong/edge"
    private var engine: YoloEngine? = null
    private val worker = Executors.newSingleThreadExecutor { r ->
        Thread(r, "huitong-infer").apply { priority = Thread.NORM_PRIORITY + 1 }
    }
    private val busy = AtomicBoolean(false)
    private val main = Handler(Looper.getMainLooper())
    private var warm = false

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, channelName)
            .setMethodCallHandler { call, result ->
                when (call.method) {
                    "load" -> {
                        val path = call.argument<String>("path")
                        if (path.isNullOrBlank()) {
                            result.error("bad_args", "缺少模型路径", null)
                            return@setMethodCallHandler
                        }
                        worker.execute {
                            try {
                                val eng = YoloEngine()
                                eng.load(path)
                                engine = eng
                                val summary = eng.summary()
                                main.post { result.success(summary) }
                            } catch (e: Throwable) {
                                main.post { result.error("load_failed", e.message ?: "模型加载失败", null) }
                            }
                        }
                    }

                    "detect" -> {
                        val nv21 = call.argument<ByteArray>("nv21")
                        val w = call.argument<Int>("width") ?: 0
                        val h = call.argument<Int>("height") ?: 0
                        val rot = call.argument<Int>("rotation") ?: 0
                        val conf = (call.argument<Double>("minConf") ?: 0.0).toFloat()
                        if (nv21 == null || w <= 0 || h <= 0) {
                            result.error("bad_args", "帧参数不完整", null)
                            return@setMethodCallHandler
                        }
                        // 引擎忙则直接丢帧：返回 null，Dart 侧按「本帧跳过」处理
                        if (!busy.compareAndSet(false, true)) {
                            result.success(null)
                            return@setMethodCallHandler
                        }
                        worker.execute {
                            try {
                                val eng = engine ?: throw IllegalStateException("模型未加载")
                                val t0 = System.nanoTime()
                                val raw = eng.detectNv21(nv21, w, h, rot)
                                val clustered = BoxCluster.postprocess(raw)
                                val inferMs = eng.lastLatencyMs
                                val totalMs = (System.nanoTime() - t0) / 1_000_000f
                                warm = true
                                val boxes = clustered
                                    .filter { it.conf >= conf }
                                    .map {
                                        mapOf(
                                            "cls" to it.cls,
                                            "conf" to it.conf,
                                            "x1" to it.x1,
                                            "y1" to it.y1,
                                            "x2" to it.x2,
                                            "y2" to it.y2,
                                            "members" to it.members,
                                        )
                                    }
                                val payload = mapOf(
                                    "boxes" to boxes,
                                    "count" to boxes.size,
                                    "inferMs" to inferMs,
                                    "totalMs" to totalMs,
                                    "warm" to warm,
                                )
                                busy.set(false)
                                main.post { result.success(payload) }
                            } catch (e: Throwable) {
                                busy.set(false)
                                main.post { result.error("infer_failed", e.message ?: "推理失败", null) }
                            }
                        }
                    }

                    "close" -> {
                        worker.execute {
                            engine?.close()
                            engine = null
                            main.post { result.success(true) }
                        }
                    }

                    else -> result.notImplemented()
                }
            }
    }

    override fun onDestroy() {
        engine?.close()
        engine = null
        worker.shutdownNow()
        super.onDestroy()
    }
}
