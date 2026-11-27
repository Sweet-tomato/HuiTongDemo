"""生成本地开发用 CA 与服务端证书, 让手机在局域网内以 HTTPS 打开 /live 并调用摄像头.

浏览器的 `getUserMedia` 只在安全上下文可用: `localhost` 或 **受信任的 HTTPS**.
手机通过 `http://192.168.x.x:8020` 访问属于不安全来源, 摄像头会被直接禁用,
所以这里生成一套"本地 CA + 服务端证书":

- `ca.pem` / `ca-key.pem`: 本地根证书, 安装到手机后才算受信任
- `server.pem` / `server-key.pem`: 由该 CA 签发, SAN 覆盖 localhost 与全部局域网 IP

直接把自签叶证书装进 iOS 是没用的——iOS 的"证书信任设置"只列根证书(CA:TRUE),
因此必须走 CA 签发这条路径(与 mkcert 的做法一致).

用法:
    python tools/gen_dev_cert.py                       # 自动探测局域网 IP
    python tools/gen_dev_cert.py --host 192.168.1.20 --host 10.0.0.5
    python tools/gen_dev_cert.py --out-dir certs --days 825 --force

配套启动: `start.ps1 -Lan -Tls`
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import socket
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = ROOT / "certs"


def local_ipv4() -> list[str]:
    """收集本机可用的 IPv4: 主机名解析 + 默认路由探测, 去重且排除回环."""
    found: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    # 不会真的发包: UDP connect 只用于让内核选出默认出口地址
    for probe in ("8.8.8.8", "1.1.1.1"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((probe, 80))
            found.append(sock.getsockname()[0])
        except OSError:
            continue
        finally:
            sock.close()
    out: list[str] = []
    for ip in found:
        if ip.startswith("127.") or ip in out:
            continue
        try:
            ipaddress.IPv4Address(ip)
        except ipaddress.AddressValueError:
            continue
        out.append(ip)
    return out


def _key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _name(common_name: str) -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "HuiTong Demo Dev"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )


def _write_key(path: Path, key: rsa.RSAPrivateKey) -> None:
    path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )


def build(out_dir: Path, hosts: list[str], days: int) -> dict[str, Path]:
    now = dt.datetime.now(dt.timezone.utc)
    out_dir.mkdir(parents=True, exist_ok=True)

    ca_key = _key()
    ca_name = _name("HuiTong Demo Local CA")
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    leaf_key = _key()
    san: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        x509.IPAddress(ipaddress.ip_address("::1")),
    ]
    for host in hosts:
        try:
            san.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            san.append(x509.DNSName(host))

    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(_name("huitong-dev"))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=min(days, 825)))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    paths = {
        "ca": out_dir / "ca.pem",
        "ca_key": out_dir / "ca-key.pem",
        "server": out_dir / "server.pem",
        "server_key": out_dir / "server-key.pem",
    }
    paths["ca"].write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    _write_key(paths["ca_key"], ca_key)
    paths["server"].write_bytes(leaf_cert.public_bytes(serialization.Encoding.PEM))
    _write_key(paths["server_key"], leaf_key)
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成本地 CA 与服务端证书（手机 HTTPS 调试用）")
    parser.add_argument("--out-dir", default=str(DEFAULT_DIR), help="输出目录, 默认 <repo>/certs")
    parser.add_argument("--host", action="append", default=[], help="额外写入 SAN 的 IP 或域名, 可重复")
    parser.add_argument("--days", type=int, default=825, help="服务端证书有效期（≤825, Safari 上限）")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的证书")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir).resolve()
    if (out_dir / "server.pem").exists() and not args.force:
        print(f"证书已存在：{out_dir}（如需重签请加 --force）")
        return 0

    hosts = list(dict.fromkeys(args.host + local_ipv4()))
    paths = build(out_dir, hosts, args.days)

    print("已生成：")
    for key in ("ca", "server", "server_key", "ca_key"):
        print(f"  {key:10s} {paths[key]}")
    print("\nSAN 覆盖：localhost, 127.0.0.1, ::1" + (", " + ", ".join(hosts) if hosts else ""))
    print("\n手机接入步骤：")
    print("  1) 启动服务： start.ps1 -Lan -Tls")
    print(f"  2) 把 {paths['ca'].name} 传到手机并安装（iOS: 描述文件；Android: 用户证书）")
    print("  3) iOS 还需到 设置 → 通用 → 关于本机 → 证书信任设置 打开完全信任")
    print("  4) 手机访问 https://<本机IP>:8443/live")
    return 0


if __name__ == "__main__":
    sys.exit(main())
