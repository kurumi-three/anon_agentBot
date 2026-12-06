#!/bin/sh
# Run from the existing Compose deployment after extracting personai-server.tar.gz.
set -eu
release=personai-server.tar.gz
service=personai
# Compose determines the target tag even for a service without an explicit image.
image=$(docker compose config --format json | python3 -c '
import json, sys
config = json.load(sys.stdin)
print(config["services"]["personai"].get("image") or config["name"] + "-personai")
')
# Supply the release itself as the context so old files in the deployment cannot enter the build.
NPM_REGISTRY="${NPM_REGISTRY:-https://registry.npmmirror.com}"
PIP_INDEX_URL="${PIP_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}"
APT_MIRROR="${APT_MIRROR:-mirrors.tuna.tsinghua.edu.cn}"
docker build \
    --build-arg "NPM_REGISTRY=$NPM_REGISTRY" \
    --build-arg "PIP_INDEX_URL=$PIP_INDEX_URL" \
    --build-arg "APT_MIRROR=$APT_MIRROR" \
    -t "$image" - < "$release"
docker compose up -d --no-build --pull never --no-deps --force-recreate "$service"
container=$(docker compose ps -q "$service")
running_id=$(docker inspect --format '{{.Image}}' "$container")
built_id=$(docker image inspect --format '{{.Id}}' "$image")
if [ "$running_id" != "$built_id" ]; then
    echo 'PersonAI 容器使用的镜像与本次构建不一致，请检查 Compose 的 image 配置。' >&2
    exit 1
fi
docker compose exec -T "$service" python - <<'PY'
import hashlib
from personai.plugins.official import load_catalog
from personai.plugins.official_install import bundled_zip, install_bundled, installed_version

catalog = load_catalog()
targets = ["builtin.qq"]
for pid in catalog:
    if pid != "builtin.qq" and installed_version(pid):
        targets.append(pid)

for pid in targets:
    entry = catalog[pid]
    path = bundled_zip(entry)
    if path is None:
        if pid == "builtin.qq":
            raise SystemExit("容器缺少随包的 QQ 插件")
        continue
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != entry.sha256:
        raise SystemExit(f"{pid} 清单期望 {entry.sha256}，容器内 {path} 实际为 {actual}")
    print(install_bundled(entry.plugin_id))
PY
docker compose restart "$service"
