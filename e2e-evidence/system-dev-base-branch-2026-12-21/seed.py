"""临时 e2e 种子：研发组 + 开发人员（带 GitLab 身份）+ 系统（未配置 dev_base_branch）。

运行前设置 VEGA_DATABASE_URL（临时 SQLite）与 VEGA_SECRET_KEY；需在 api/ 下用
`uv run python ../../e2e-evidence/system-dev-base-branch-2026-12-21/seed.py` 执行。
"""

import asyncio

from vega.auth import bootstrap_admin, hash_password
from vega.config import get_settings
from vega.crypto import encrypt
from vega.db import init_db, sessionmaker
from vega.models import (
    DevGroup,
    GroupMember,
    Person,
    PersonGitlabAccount,
    RunnerNode,
    System,
    utcnow,
)


async def main() -> None:
    await init_db()
    secret = get_settings().secret_key
    async with sessionmaker()() as db:
        await bootstrap_admin(db)
        group = DevGroup(
            name="基础分支研发组",
            gitlab_base_url="http://gitlab.e2e.test",
            gitlab_token_enc=encrypt(secret, "gl-token"),
            octo_group_no="",
            am_team_id="team-e2e",
            webhook_secret="e2e-whs",
        )
        db.add(group)
        await db.flush()
        person = Person(
            name="E2E 开发",
            username="e2e_dev",
            gitlab_username="e2e_dev",
            gitlab_email="e2e_dev@test.cn",
            password_hash=hash_password("pw"),
            roles=["product", "dev"],
        )
        db.add(person)
        await db.flush()
        acc = PersonGitlabAccount(
            person_id=person.id,
            base_url="http://gitlab.e2e.test",
            username="e2e_dev",
            token_enc=encrypt(secret, "gl-token"),
        )
        db.add(acc)
        await db.flush()
        db.add(GroupMember(group_id=group.id, person_id=person.id, gitlab_account_id=acc.id))
        project = System(
            group_id=group.id,
            gitlab_project_id=1001,
            path="team/alert-center",
            name="告警中心",
            code_prefix="ALT",
            default_branch="master",
            mr_target_branch="nightly",
        )
        db.add(project)
        db.add(RunnerNode(name="node-e2e", token_hash="e2e-node", status="online", last_heartbeat=utcnow()))
        await db.commit()
        print({"group_id": group.id, "person_id": person.id, "system_id": project.id})


asyncio.run(main())
