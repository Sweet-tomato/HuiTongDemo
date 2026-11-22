//! Rust sidecar 基准服务器（零依赖，仅用 std）。
//! 模拟"把检测/研判外包给独立 Rust 服务"的 IPC 形态：
//! 支持 HTTP/1.1 keep-alive，同时监听 TCP 回环与 unix domain socket。
//! 编译：rustc -O sidecar.rs -o sidecar
//! 运行：./sidecar   （TCP 127.0.0.1:18090 + UDS /tmp/sidecar.sock）

use std::io::{Read, Write};
use std::net::TcpListener;
use std::os::unix::net::UnixListener;
use std::thread;

// 模拟一次检测响应（约 200B 的检测结果 JSON）
const BODY: &str = "{\"detections\":[{\"class_key\":\"overflow\",\"confidence\":0.91,\
\"bbox\":[0.30,0.35,0.62,0.80],\"model\":\"yolov8n\"}],\"infer_ms\":12.3}";

fn find_subslice(hay: &[u8], needle: &[u8]) -> Option<usize> {
    hay.windows(needle.len()).position(|w| w == needle)
}

fn serve<S: Read + Write>(mut s: S) {
    let mut buf = vec![0u8; 8 * 1024 * 1024];
    let mut filled = 0usize;
    loop {
        let head_end = loop {
            if let Some(p) = find_subslice(&buf[..filled], b"\r\n\r\n") {
                break p;
            }
            match s.read(&mut buf[filled..]) {
                Ok(0) | Err(_) => return,
                Ok(n) => filled += n,
            }
        };
        let head = String::from_utf8_lossy(&buf[..head_end]);
        let mut content_len = 0usize;
        for line in head.lines() {
            let l = line.to_ascii_lowercase();
            if let Some(v) = l.strip_prefix("content-length:") {
                content_len = v.trim().parse().unwrap_or(0);
            }
        }
        let need = head_end + 4 + content_len;
        while filled < need {
            match s.read(&mut buf[filled..]) {
                Ok(0) | Err(_) => return,
                Ok(n) => filled += n,
            }
        }
        let resp = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{}",
            BODY.len(),
            BODY
        );
        if s.write_all(resp.as_bytes()).is_err() {
            return;
        }
        buf.copy_within(need..filled, 0);
        filled -= need;
    }
}

fn main() {
    thread::spawn(|| {
        let listener = TcpListener::bind("127.0.0.1:18090").expect("bind tcp");
        for conn in listener.incoming().flatten() {
            thread::spawn(move || serve(conn));
        }
    });
    let sock = "/tmp/sidecar.sock";
    let _ = std::fs::remove_file(sock);
    let ulistener = UnixListener::bind(sock).expect("bind uds");
    for conn in ulistener.incoming().flatten() {
        thread::spawn(move || serve(conn));
    }
}
