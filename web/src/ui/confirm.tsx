import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../components/motion/center-morph-modal";
import { Button } from "../components/motion/button/index";

import { getConfirmState, settleConfirm, subscribeConfirm } from "./confirmStore";

export { confirm, type ConfirmOptions } from "./confirmStore";

export function ConfirmHost() {
  const { t } = useTranslation();
  const [current, setCurrent] = useState(getConfirmState());

  useEffect(() => subscribeConfirm(() => setCurrent(getConfirmState())), []);

  const opts = current?.opts;
  const label = typeof opts?.title === "string" ? opts.title : t("common.confirm");

  return (
    <CenterMorphModal
      open={!!current}
      onOpenChange={(open) => {
        if (!open) settleConfirm(false);
      }}
    >
      <CenterMorphModalContent
        ariaLabel={label}
        showCloseButton={false}
        className="max-w-[400px]"
      >
        {opts ? (
          <div className="p-6">
            <h2 className="m-0 text-base font-semibold text-foreground">
              {opts.title}
            </h2>
            {opts.description ? (
              <p className="mt-2 text-[0.8125rem] leading-relaxed text-muted-foreground">
                {opts.description}
              </p>
            ) : null}
            <div className="mt-6 flex justify-end gap-2">
              <Button
                variant="outline"
                size="sm"
                className="rounded-lg"
                onClick={() => settleConfirm(false)}
              >
                {opts.cancelText ?? t("common.cancel")}
              </Button>
              <Button
                size="sm"
                className={
                  opts.danger
                    ? "rounded-lg bg-destructive hover:bg-destructive/90"
                    : "rounded-lg"
                }
                onClick={() => settleConfirm(true)}
              >
                {opts.confirmText ?? t("common.confirm")}
              </Button>
            </div>
          </div>
        ) : null}
      </CenterMorphModalContent>
    </CenterMorphModal>
  );
}