import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { qa, type QaCase } from "../../qa";
import { Hint } from "./kit";

/** 旧链接 /qa/cases/:cid → 解析到所属功能页并自动打开该用例。 */
export default function QaCaseRedirect() {
  const { t } = useTranslation();
  const { cid } = useParams();
  const nav = useNavigate();
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    if (!cid) return;
    qa<QaCase>(`/api/cases/${cid}`)
      .then((c) => {
        if (!alive) return;
        nav(`/qa/features/${c.feature_id}?case=${cid}`, { replace: true });
      })
      .catch((e: any) => alive && setError(e?.message || t("qa.unreachable")));
    return () => {
      alive = false;
    };
  }, [cid, nav, t]);

  return (
    <div className="px-4 py-6 sm:px-6">
      {error ? <Hint tone="danger">{error}</Hint> : <Hint>{t("qa.common.loading")}</Hint>}
    </div>
  );
}
