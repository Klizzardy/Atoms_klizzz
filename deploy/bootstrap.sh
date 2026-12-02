#!/bin/bash
# 服务器一次性初始化（幂等，可重复执行）。示例脚本，路径、仓库地址和服务名按实际环境修改。
#
# 用法：
#   sudo bash deploy/bootstrap.sh
#   sudo REPO_URL=git@github.com:your-name/your-repo.git bash deploy/bootstrap.sh
#   sudo MYSQL_ROOT_PASSWORD=xxx bash deploy/bootstrap.sh
#   sudo DB_PASSWORD='现有密码' SKIP_DB_SETUP=1 bash deploy/bootstrap.sh
#
# SKIP_DB_SETUP=1：库和 atmos_user 已经建好，只建表、写 .env、装依赖、起服务。
# 此时必须提供 DB_PASSWORD（或已存在 .env），否则无法写连接配置。
set -euo pipefail

APP_DIR=/opt/atoms-workbench
REPO_URL=${REPO_URL:-git@github.com:your-name/your-repo.git}
SKIP_DB_SETUP=${SKIP_DB_SETUP:-0}

if [ "$(id -u)" -ne 0 ]; then
    echo "请用 root 运行：sudo bash deploy/bootstrap.sh" >&2
    exit 1
fi

# 1. 代码
if [ ! -d "$APP_DIR/.git" ]; then
    mkdir -p "$(dirname "$APP_DIR")"
    git clone "$REPO_URL" "$APP_DIR"
else
    git -C "$APP_DIR" pull --quiet origin main
fi
cd "$APP_DIR"

# 2. .env
if [ -f .env ]; then
    DB_PASSWORD=$(sed -n 's/^DB_PASSWORD=//p' .env | head -1)
    echo ".env 已存在，沿用其中的数据库密码"
else
    if [ -z "${DB_PASSWORD:-}" ]; then
        if [ "$SKIP_DB_SETUP" = "1" ]; then
            echo "SKIP_DB_SETUP=1 时必须提供 DB_PASSWORD，和服务器上已建用户保持一致" >&2
            exit 1
        fi
        DB_PASSWORD=$(openssl rand -hex 16)
    fi
    read -rsp "百炼 DASHSCOPE_API_KEY: " DASH_KEY; echo
    cat > .env <<EOF
DASHSCOPE_API_KEY=$DASH_KEY
AGENTSTUDIO_BASE=https://<workspace-id>.cn-beijing.maas.aliyuncs.com/api/v1/agentstudio
AGENT_ID=agent_xxx
ENVIRONMENT_ID=env_xxx
SECRET_KEY=$(openssl rand -hex 32)
DB_HOST=127.0.0.1
DB_PORT=3306
DB_USER=atmos_user
DB_PASSWORD=$DB_PASSWORD
DB_NAME=atmos
PUBLIC_BASE_URL=https://example.com/atoms/
COOKIE_SECURE=1
JOB_TIMEOUT_SECONDS=1800
INVITE_SESSION_DAYS=90
SESSION_COOKIE_PATH=/atoms
ANON_ENABLED=1
ANON_HOURLY_LIMIT=2
ANON_OWNER_DAILY_LIMIT=3
ANON_IP_DAILY_LIMIT=3
ANON_GLOBAL_DAILY_LIMIT=20
ANON_JOB_TIMEOUT_SECONDS=600
ANON_MAX_PROMPT=2000
GLOBAL_DAILY_LIMIT=100
EOF
    chmod 600 .env
    echo "已写入 $APP_DIR/.env"
fi

if [ -z "$DB_PASSWORD" ]; then
    echo "读取不到 DB_PASSWORD，请检查 $APP_DIR/.env" >&2
    exit 1
fi

DB_USER=$(sed -n 's/^DB_USER=//p' .env | head -1)
DB_NAME=$(sed -n 's/^DB_NAME=//p' .env | head -1)
DB_USER=${DB_USER:-atmos_user}
DB_NAME=${DB_NAME:-atmos}

# 3. MySQL
if [ "$SKIP_DB_SETUP" = "1" ]; then
    # 库和用户已经建好，直接用应用账号建表，完全不需要 MySQL root 密码。
    # 必须走 127.0.0.1，账号授权的是 'atmos_user'@'127.0.0.1'，不是 @localhost。
    echo "用 $DB_USER@127.0.0.1 建表（不经过 root）"
    MYSQL_PWD="$DB_PASSWORD" mysql -h127.0.0.1 -P3306 \
        -u"$DB_USER" "$DB_NAME" < app/schema.sql
else
    MYSQL=(mysql -uroot)
    if [ -n "${MYSQL_ROOT_PASSWORD:-}" ]; then
        MYSQL=(mysql -uroot -p"$MYSQL_ROOT_PASSWORD")
    fi
    "${MYSQL[@]}" <<SQL
CREATE DATABASE IF NOT EXISTS atmos
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'atmos_user'@'127.0.0.1' IDENTIFIED BY '$DB_PASSWORD';
ALTER USER 'atmos_user'@'127.0.0.1' IDENTIFIED BY '$DB_PASSWORD';
GRANT ALL PRIVILEGES ON atmos.* TO 'atmos_user'@'127.0.0.1';
FLUSH PRIVILEGES;
SQL
    "${MYSQL[@]}" < app/schema.sql
fi

# 4. 虚拟环境 + 依赖
python3 -m venv .venv
./.venv/bin/pip install -q --upgrade pip
./.venv/bin/pip install -q -r requirements.txt

# 5. supervisor
mkdir -p /etc/supervisor/conf.d
install -m 644 deploy/supervisor-atoms-web.conf /etc/supervisor/conf.d/atoms-web.conf
install -m 644 deploy/supervisor-atoms-worker.conf /etc/supervisor/conf.d/atoms-worker.conf
supervisorctl reread
supervisorctl update
supervisorctl restart atoms-web atoms-worker

# 6. 健康检查
for i in 1 2 3 4 5; do
    if curl -fsS http://127.0.0.1:5002/healthz >/dev/null 2>&1; then
        break
    fi
    sleep 2
done
curl -fsS http://127.0.0.1:5002/healthz && echo

cat <<'TIPS'

完成。还需要两步：
1) 按 deploy/nginx.conf.example 配置反向代理并 reload nginx。
2) 生成一张自己的邀请码，并在浏览器里兑换一次：
   ./.venv/bin/python scripts/invite.py mint --label owner
TIPS
