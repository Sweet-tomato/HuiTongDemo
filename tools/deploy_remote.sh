#!/usr/bin/env bash
# CD 远端部署脚本: 由 GitHub Actions scp 到服务器后执行.
# 前置: /opt/huitong/src 已同步源码; /opt/huitong/model 模型卷与
#       /opt/huitong/huitong.env 环境文件为持久资产, 不在同步范围.
# pipefail 必开: docker build | tail 管道曾吞掉构建失败(429 拉不到基础镜像),
# 导致继续用旧镜像替换容器并报"验收通过"的假成功.
set -eo pipefail
cd /opt/huitong/src

echo "== 构建(层缓存, 日常秒级) =="
docker build -q -t huitong-demo:slim --build-arg PIP_INDEX=https://mirrors.aliyun.com/pypi/simple/ --build-arg APT_MIRROR=mirrors.aliyun.com --build-arg TORCH_INDEX=https://mirrors.aliyun.com/pypi/simple/ --build-arg TORCH_FINDLINKS=https://mirrors.aliyun.com/pytorch-wheels/cpu/ . | tail -1

if docker ps --format '{{.Names}}' | grep -q '^huitong$'; then
  CUR=$(docker inspect huitong --format '{{.Image}}')
  docker tag "$CUR" huitong-demo:rollback 2>/dev/null || true
  echo "已备份现行镜像为 rollback"
fi

echo "== 替换容器 =="
docker stop huitong >/dev/null 2>&1 || true
docker rm huitong >/dev/null 2>&1 || true
docker run -d --name huitong --restart unless-stopped \
  -p 8020:8020 \
  -v huitong-data:/data \
  -v /opt/huitong/model:/app/model:ro \
  --env-file /opt/huitong/huitong.env \
  huitong-demo:slim

echo "== 等待健康 + 黑盒冒烟 =="
ok=0
for i in $(seq 1 30); do
  curl -sf http://127.0.0.1:8020/api/v1/health >/dev/null && { ok=1; break; }
  sleep 3
done

pass=0
if [ "$ok" = "1" ]; then
  python3 /opt/huitong/src/tools/smoke_system.py http://127.0.0.1:8020 && pass=1
fi

if [ "$pass" = "1" ]; then
  echo "== 部署验收通过 =="
  exit 0
fi

echo "== 验收失败, 回滚 =="
docker stop huitong >/dev/null 2>&1 || true
docker rm huitong >/dev/null 2>&1 || true
if docker images -q huitong-demo:rollback | grep -q .; then
  docker run -d --name huitong --restart unless-stopped \
    -p 8020:8020 \
    -v huitong-data:/data \
    -v /opt/huitong/model:/app/model:ro \
    --env-file /opt/huitong/huitong.env \
    huitong-demo:rollback
  echo "已回滚到上一镜像"
fi
exit 1
