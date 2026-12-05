-- V2.2.1 PostgreSQL 16+ 数据库与双角色（读写 pa_app + 只读 pa_readonly）初始化脚本
-- 说明：psql 变量在 DO $$ 内部不会被展开，先通过 set_config 传入会话参数再由 current_setting 读取。

SELECT set_config('pa.app_pw', :'app_pw', false);
SELECT set_config('pa.ro_pw', :'ro_pw', false);

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'pa_app') THEN
        EXECUTE format('CREATE ROLE pa_app WITH LOGIN PASSWORD %L', current_setting('pa.app_pw'));
    ELSE
        EXECUTE format('ALTER ROLE pa_app WITH PASSWORD %L', current_setting('pa.app_pw'));
    END IF;

    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'pa_readonly') THEN
        EXECUTE format('CREATE ROLE pa_readonly WITH LOGIN PASSWORD %L', current_setting('pa.ro_pw'));
    ELSE
        EXECUTE format('ALTER ROLE pa_readonly WITH PASSWORD %L', current_setting('pa.ro_pw'));
    END IF;
END
$$;

SELECT 'CREATE DATABASE trading_pa OWNER pa_app ENCODING ''UTF8'''
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'trading_pa')\gexec

\connect trading_pa

-- 默认时区锁死为 UTC，彻底避免跨夏冬令时偏差
ALTER DATABASE trading_pa SET timezone TO 'UTC';

-- 授权 pa_app 完整读写 DDL/DML 权限
GRANT ALL PRIVILEGES ON DATABASE trading_pa TO pa_app;
GRANT ALL ON SCHEMA public TO pa_app;

-- 严格限制 pa_readonly 为只读角色（供 tools/replay_run.py 与未来 Web 台使用）
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE trading_pa TO pa_readonly;
GRANT USAGE ON SCHEMA public TO pa_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO pa_readonly;
ALTER DEFAULT PRIVILEGES FOR ROLE pa_app IN SCHEMA public
    GRANT SELECT ON TABLES TO pa_readonly;
ALTER ROLE pa_readonly SET default_transaction_read_only = on;
