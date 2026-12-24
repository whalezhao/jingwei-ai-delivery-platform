/**
 * 侧栏底部的 AI 表情球。
 *
 * 引擎来自 https://github.com/tycoding/grok-ball （MIT），运行时放在 public/grok-ball.f2686c92a7.js（文件名带内容哈希，可长缓存），
 * 按需加载，避免打进首屏包。情绪由 ball.ts 总线驱动；悬停、失焦、久坐这里自己管。
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { flashBall, useBallEmotion } from "../ball";
import { useAnimatedSidebar } from "./motion/animated-sidebar";

type Engine = {
  setActive(on: boolean): void;
  setEmotion(id: string): boolean;
  setGaze(x: number, y: number): void;
  spin(): void;
  burst(count?: number): void;
  destroy(): void;
};

const reduceMotion = () =>
  typeof window.matchMedia === "function" &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

let loading: Promise<{ create: (el: Element, opts?: Record<string, unknown>) => Engine }> | null =
  null;

function loadEngine() {
  const w = window as any;
  if (w.GrokBall) return Promise.resolve(w.GrokBall);
  loading ??= new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = "/grok-ball.f2686c92a7.js";
    s.async = true;
    s.onload = () => (w.GrokBall ? resolve(w.GrokBall) : reject(new Error("GrokBall missing")));
    s.onerror = () => {
      loading = null; // 下次挂载再试
      reject(new Error("grok-ball load failed"));
    };
    document.head.appendChild(s);
  });
  return loading;
}

const IDLE = [
  [10 * 60_000, "00"],
  [3 * 60_000, "15"],
  [60_000, "04"],
] as const;

export default function GrokBall() {
  const { state } = useAnimatedSidebar();
  const emotion = useBallEmotion();
  const hostRef = useRef<HTMLDivElement>(null);
  const engineRef = useRef<Engine | null>(null);
  const [hover, setHover] = useState<string | null>(null);
  const [blurred, setBlurred] = useState(false);
  const [idle, setIdle] = useState<string | null>(null);
  const hoverTimer = useRef<number | undefined>(undefined);
  const hoverRef = useRef(false);
  const offTimer = useRef<number | undefined>(undefined);

  /**
   * 表情球默认静置（只渲染静帧）：引擎每帧都会改写 SVG 的 transform / d 等属性，
   * 常驻 rAF 会让浏览器持续布局+重绘，静置 GPU 占用明显偏高。
   * 只在唤醒期间（悬停、点击反馈等）启动 rAF，结束后停回静帧。
   */
  const wake = useCallback((ms?: number) => {
    if (reduceMotion()) return;
    const engine = engineRef.current;
    if (!engine) return;
    engine.setActive(true);
    if (offTimer.current !== undefined) {
      window.clearTimeout(offTimer.current);
      offTimer.current = undefined;
    }
    if (ms !== undefined) {
      offTimer.current = window.setTimeout(() => {
        offTimer.current = undefined;
        if (!hoverRef.current) engineRef.current?.setActive(false);
      }, ms);
    }
  }, []);

  const size = state === "collapsed" ? 36 : 112;
  const shown = hover ?? (blurred ? "06" : null) ?? idle ?? emotion;

  useEffect(() => {
    let dead = false;
    loadEngine()
      .then((Grok) => {
        if (dead || !hostRef.current) return;
        if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
        engineRef.current = Grok.create(hostRef.current, {
          emotion: "02",
          label: "AI",
          eyeScale: 1.15,
          autostart: false, // 静置不跑 rAF，见 wake()
        });
        flashBall("05", 2500); // 加载苏醒
        wake(2600); // 苏醒动画播完即停
      })
      .catch(() => {});
    return () => {
      dead = true;
      window.clearTimeout(hoverTimer.current);
      window.clearTimeout(offTimer.current);
      engineRef.current?.destroy();
      engineRef.current = null;
    };
  }, [wake]);

  useEffect(() => {
    engineRef.current?.setEmotion(shown);
  }, [shown]);

  // 标签页不可见时停掉唤醒动画，回来若仍在悬停再继续
  useEffect(() => {
    const onVisibility = () => {
      if (document.hidden) engineRef.current?.setActive(false);
      else if (hoverRef.current) wake();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
  }, [wake]);

  // 眼神跟随光标
  useEffect(() => {
    const gaze = (e: PointerEvent) => {
      const box = hostRef.current?.getBoundingClientRect();
      if (!box || !engineRef.current) return;
      const clamp = (v: number) => Math.max(-1, Math.min(1, v));
      engineRef.current.setGaze(
        clamp((e.clientX - box.left - box.width / 2) / (box.width / 2)),
        clamp((e.clientY - box.top - box.height / 2) / (box.height / 2)),
      );
    };
    window.addEventListener("pointermove", gaze, { passive: true });
    return () => window.removeEventListener("pointermove", gaze);
  }, []);

  // 久无操作：04 发呆 → 15 疲惫 → 00 睡眠；有动作就唤醒回正常状态
  useEffect(() => {
    let last = Date.now();
    let wasIdle = false;
    const active = () => {
      last = Date.now();
      if (wasIdle) {
        wasIdle = false;
        setIdle(null);
        flashBall("01", 1800);
      }
    };
    const events: (keyof WindowEventMap)[] = ["pointermove", "keydown", "wheel", "touchstart"];
    events.forEach((n) => window.addEventListener(n, active, { passive: true }));
    const timer = window.setInterval(() => {
      const quiet = Date.now() - last;
      const next = IDLE.find(([ms]) => quiet >= ms)?.[1] ?? null;
      if (next) wasIdle = true;
      setIdle((cur) => (cur === next ? cur : next));
    }, 5000);
    return () => {
      events.forEach((n) => window.removeEventListener(n, active));
      window.clearInterval(timer);
    };
  }, []);

  // 切到别的窗口：06 休眠；回来 01 唤醒
  useEffect(() => {
    const blur = () => setBlurred(true);
    const focus = () => {
      setBlurred((was) => {
        if (was) flashBall("01", 1800);
        return false;
      });
    };
    window.addEventListener("blur", blur);
    window.addEventListener("focus", focus);
    return () => {
      window.removeEventListener("blur", blur);
      window.removeEventListener("focus", focus);
    };
  }, []);

  const enter = () => {
    hoverRef.current = true;
    wake();
    setHover("03"); // 好奇
    window.clearTimeout(hoverTimer.current);
    hoverTimer.current = window.setTimeout(() => setHover("14"), 2000); // 盯久了害羞
  };
  const leave = () => {
    hoverRef.current = false;
    window.clearTimeout(hoverTimer.current);
    setHover(null);
    if (offTimer.current === undefined) engineRef.current?.setActive(false);
  };
  const click = () => {
    window.clearTimeout(hoverTimer.current);
    setHover(null);
    flashBall("07", 2200); // 抖动唤醒
    wake(2600);
    engineRef.current?.spin();
    engineRef.current?.burst(12);
  };

  return (
    <div
      ref={hostRef}
      role="presentation"
      title="AI"
      onClick={click}
      onPointerEnter={enter}
      onPointerLeave={leave}
      style={{ width: size, height: size }}
      className="mx-auto cursor-pointer transition-[width,height] duration-300"
    />
  );
}
