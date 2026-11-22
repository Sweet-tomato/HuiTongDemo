//! huitong_rs：把 VisionFillEstimator.estimate 的几何判定忠实移植到 Rust，
//! 用于测量"进程内 Rust 扩展（PyO3）"相对纯 Python 的真实加速比与调用开销。
//!
//! 逻辑与 app/fill_estimate.py 一一对应：
//!   1) overflow∩bin → vision-overflow（0.90~0.99）
//!   2) litter 落在 bin 附近 → vision-litter（0.80，低置信度）
//!   3) 只有 overflow 没有 bin → vision-overflow-orphan（0.92）
//!   4) 干净画面 → None

use pyo3::prelude::*;

type Bbox = (f64, f64, f64, f64);
const PAD: f64 = 0.15;
const FILL_OVERFLOW_FLOOR: f64 = 0.90;
const FILL_LITTER_VALUE: f64 = 0.80;

#[inline]
fn area(b: &Bbox) -> f64 {
    (b.2 - b.0).max(0.0) * (b.3 - b.1).max(0.0)
}

#[inline]
fn intersection(a: &Bbox, b: &Bbox) -> f64 {
    let x1 = a.0.max(b.0);
    let y1 = a.1.max(b.1);
    let x2 = a.2.min(b.2);
    let y2 = a.3.min(b.3);
    (x2 - x1).max(0.0) * (y2 - y1).max(0.0)
}

#[inline]
fn center(b: &Bbox) -> (f64, f64) {
    ((b.0 + b.2) / 2.0, (b.1 + b.3) / 2.0)
}

#[inline]
fn near(b: &Bbox, t: &Bbox) -> bool {
    let (cx, cy) = center(b);
    let (w, h) = (t.2 - t.0, t.3 - t.1);
    cx >= t.0 - w * PAD && cx <= t.2 + w * PAD && cy >= t.1 - h * PAD && cy <= t.3 + h * PAD
}

#[inline]
fn round3(v: f64) -> f64 {
    (v * 1000.0).round() / 1000.0
}

/// detections: [(class_key, confidence, (x1,y1,x2,y2)), ...]
/// 返回 (value, confidence, method)；无证据返回 None——与 Python 版语义一致
#[pyfunction]
fn estimate_fill(detections: Vec<(String, f64, Bbox)>) -> Option<(f64, f64, &'static str)> {
    let bins: Vec<&(String, f64, Bbox)> = detections.iter().filter(|d| d.0 == "bin").collect();
    let overflow: Vec<&(String, f64, Bbox)> = detections.iter().filter(|d| d.0 == "overflow").collect();
    let litter: Vec<&(String, f64, Bbox)> = detections.iter().filter(|d| d.0 == "litter").collect();

    // 1) 溢出框与桶框重叠：最直接的证据
    let mut best_ratio = 0.0f64;
    let mut best_conf = 0.0f64;
    for det in &overflow {
        for b in &bins {
            let bin_area = area(&b.2);
            if bin_area <= 0.0 {
                continue;
            }
            let ratio = intersection(&det.2, &b.2) / bin_area;
            if ratio > 0.0 && ratio > best_ratio {
                best_ratio = ratio;
                best_conf = det.1;
            }
        }
    }
    if best_ratio > 0.0 {
        let value = (FILL_OVERFLOW_FLOOR + 0.09 * (best_ratio / 0.30).min(1.0)).min(0.99);
        let confidence = (0.55 + 0.4 * best_conf).min(0.95);
        return Some((round3(value), round3(confidence), "vision-overflow"));
    }

    // 2) 落地垃圾落在桶附近：间接证据
    if !bins.is_empty() {
        let near_max = litter
            .iter()
            .filter(|d| bins.iter().any(|b| near(&d.2, &b.2)))
            .map(|d| d.1)
            .fold(0.0f64, f64::max);
        if near_max > 0.0 {
            let confidence = (0.35 + 0.3 * near_max).min(0.6);
            return Some((FILL_LITTER_VALUE, round3(confidence), "vision-litter"));
        }
    }

    // 3) 只有溢出没有桶框：仍可判"已溢出"，置信度略低
    if !overflow.is_empty() {
        let mc = overflow.iter().map(|d| d.1).fold(0.0f64, f64::max);
        let confidence = (0.45 + 0.35 * mc).min(0.8);
        return Some((0.92, round3(confidence), "vision-overflow-orphan"));
    }

    // 4) 画面干净：不判断
    None
}

#[pymodule]
fn huitong_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(estimate_fill, m)?)?;
    Ok(())
}
