# migrations — Alembic 迁移

## Overview

qa 服务的 schema 唯一来源。启动时 `app/migrate.py` 在线程里执行 `alembic upgrade head`，因此每次改 `app/models.py` 里的 `qa_*` 模型都必须新增一个 revision。Alembic 的版本表被隔离为 `qa_alembic_version`，不会碰到经纬AI研发交付平台自己的迁移历史；`include_object` 只放行 `qa_` 前缀的表。

注意：本目录原有 Alembic 自带的 `README`（无扩展名），本文件是 EGM 契约，不替换它。

## Interface

- `env.py` — 从 `DATABASE_URL` 或 `get_settings().database_url` 取连接串；`version_table="qa_alembic_version"`；`compare_type=True`。
- `script.py.mako` — revision 模板（revision / down_revision / branch_labels / depends_on）。
- `versions/QA1..qa0007` — 线性迁移链，详见 [./versions/README.md](./versions/README.md)。

## Invariants

- 迁移链必须保持单线：`qa0001 → qa0002 → qa0003 → qa0004 → qa0005 → qa0006 → qa0007`，新 revision 只能接在链尾 [versions/qa0007_debug_cache.py:down_revision]。
- 只建/改 `qa_*` 对象；经纬AI研发交付平台的 `project` / `person` / `dev_system` / `requirement` 假定已存在 [versions/qa0001_baseline.py:upgrade]。
- 升级在应用 lifespan 中自动执行；迁移失败会阻止服务启动，不能靠手工 `create_all` 兜底 [app/migrate.py:run_migrations]。
- 生产库不允许跳 revision 或手工改 schema；升级前需备份，`qa0003` 含数据搬迁与不可逆信息损失 [versions/qa0003_project_environments.py:upgrade]。

## Side Effects

- 对共享 PostgreSQL 执行 DDL（CREATE/ALTER/DROP TABLE、索引、约束）。
- `qa0001` 通过 `Base.metadata.create_all(tables=_qa_tables())` 建立全部 `qa_*` 表。
- `qa0003` 额外执行数据 DML：环境表重命名、`project_id` 回填、无主环境删除、变量迁移。

## Verification

- Schema 升级：`cd qa && uv run alembic upgrade head`（正常由服务启动自动执行）
- Run: `cd qa && uv run pytest -q`