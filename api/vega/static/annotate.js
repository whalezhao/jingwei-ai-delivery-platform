/* 经纬微调预览标注脚本：由 Preview Gateway 注入预览 HTML（不写入业务仓库）。
 *
 * 能力：
 *  - 悬浮工具栏「选择元素」→ hover 高亮 → 点击弹批注框（可多条、可附截图）
 *  - 「添加到会话」→ postMessage 到 Vega web origin（只发配置的 origin，不用 *）
 *  - 标注字段：route/url/selector/xpath/tag/text/outer_html/rect/viewport/screenshot/note
 */
(function () {
  if (window.__VEGA_ANNOTATE_LOADED__) return;
  window.__VEGA_ANNOTATE_LOADED__ = true;

  var CFG = window.__VEGA_PREVIEW__ || {};
  var WEB_ORIGIN = String(CFG.web_origin || "").replace(/\/+$/, "");

  var pending = [];
  var selecting = false;
  var hovered = null;
  var currentEl = null;
  var overlayHost = null;
  var shadow = null;
  var boxEl = null;
  var panelEl = null;
  var toolbarCountEl = null;
  var pendingListEl = null;
  var sendBtn = null;
  var STORE_KEY = "vega-annotate-pending:" + String(CFG.thread_id || "") + ":" + String(CFG.system_id || "");

  // hash 路由的页面在 #/xxx；history 路由在 pathname + search
  function currentRoute() {
    var hash = window.location.hash || "";
    if (hash === "#/" || hash === "#") return "/";
    if (hash.indexOf("#/") === 0) return hash;
    return window.location.pathname + window.location.search;
  }

  function loadPending() {
    try {
      var raw = window.sessionStorage.getItem(STORE_KEY);
      var arr = raw ? JSON.parse(raw) : [];
      if (Array.isArray(arr)) pending = arr;
    } catch (e) {
      pending = [];
    }
  }

  function savePending() {
    try {
      if (!pending.length) window.sessionStorage.removeItem(STORE_KEY);
      else window.sessionStorage.setItem(STORE_KEY, JSON.stringify(pending));
    } catch (e) {
      // sessionStorage 配额不足时降级为不带截图，避免整条批注丢失
      try {
        window.sessionStorage.setItem(STORE_KEY, JSON.stringify(pending.map(function (a) {
          var c = Object.assign({}, a);
          delete c.screenshot_data;
          return c;
        })));
      } catch (e2) {
        /* 内存态继续可用 */
      }
    }
  }

  function h(tag, attrs, children) {
    var el = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        if (k === "style" && typeof attrs[k] === "object") {
          Object.assign(el.style, attrs[k]);
        } else if (k.indexOf("on") === 0 && typeof attrs[k] === "function") {
          el.addEventListener(k.slice(2).toLowerCase(), attrs[k]);
        } else if (k === "text") {
          el.textContent = attrs[k];
        } else {
          el.setAttribute(k, attrs[k]);
        }
      });
    }
    (children || []).forEach(function (c) {
      if (c == null) return;
      el.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return el;
  }

  function cssPath(el) {
    if (!(el instanceof Element)) return "";
    if (el.id) return "#" + CSS.escape(el.id);
    var parts = [];
    var cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.documentElement) {
      var part = cur.tagName.toLowerCase();
      var cls = (cur.getAttribute("class") || "")
        .trim()
        .split(/\s+/)
        .filter(function (c) {
          return c && !/^(ng-|is-|css-|sc-|ant-.*-(enter|leave))/.test(c) && /^[a-zA-Z_][\w-]*$/.test(c);
        })
        .slice(0, 2);
      if (cls.length) part += "." + cls.map(function (c) { return CSS.escape(c); }).join(".");
      var parent = cur.parentElement;
      if (parent) {
        var sibs = Array.prototype.filter.call(parent.children, function (c) {
          return c.tagName === cur.tagName;
        });
        if (sibs.length > 1) part += ":nth-of-type(" + (sibs.indexOf(cur) + 1) + ")";
      }
      parts.unshift(part);
      if (parent && parent.id) {
        parts.unshift("#" + CSS.escape(parent.id));
        break;
      }
      cur = parent;
    }
    return parts.join(" > ");
  }

  function xpathOf(el) {
    if (!(el instanceof Element)) return "";
    var segs = [];
    var cur = el;
    while (cur && cur.nodeType === 1) {
      var idx = 1;
      var sib = cur.previousElementSibling;
      while (sib) {
        if (sib.tagName === cur.tagName) idx++;
        sib = sib.previousElementSibling;
      }
      segs.unshift(cur.tagName.toLowerCase() + "[" + idx + "]");
      cur = cur.parentElement;
    }
    return "/html/" + segs.join("/");
  }

  function collect(el) {
    var rect = el.getBoundingClientRect();
    var text = (el.innerText || el.textContent || "").trim().replace(/\s+/g, " ").slice(0, 200);
    var html = el.outerHTML || "";
    if (html.length > 5000) html = html.slice(0, 5000) + "…";
    return {
      kind: "element",
      route: currentRoute(),
      url: window.location.href,
      selector: cssPath(el),
      xpath: xpathOf(el),
      tag: (el.tagName || "").toLowerCase(),
      text: text,
      outer_html: html,
      rect: { x: Math.round(rect.x), y: Math.round(rect.y), w: Math.round(rect.width), h: Math.round(rect.height) },
      viewport: { w: window.innerWidth, h: window.innerHeight },
      note: "",
    };
  }

  function captureScreenshot(el) {
    return new Promise(function (resolve) {
      var hc = window.html2canvas;
      if (typeof hc !== "function") {
        resolve(null);
        return;
      }
      var hostWas = overlayHost ? overlayHost.style.display : "";
      if (overlayHost) overlayHost.style.display = "none";
      try {
        hc(el, { backgroundColor: null, useCORS: true, logging: false, scale: 1 })
          .then(function (canvas) {
            if (overlayHost) overlayHost.style.display = hostWas;
            resolve(canvas.toDataURL("image/png"));
          })
          .catch(function () {
            if (overlayHost) overlayHost.style.display = hostWas;
            resolve(null);
          });
      } catch (e) {
        if (overlayHost) overlayHost.style.display = hostWas;
        resolve(null);
      }
    });
  }

  function drawBox(rect) {
    if (!boxEl) return;
    if (!rect) {
      boxEl.style.display = "none";
      return;
    }
    boxEl.style.display = "block";
    boxEl.style.left = rect.left + "px";
    boxEl.style.top = rect.top + "px";
    boxEl.style.width = rect.width + "px";
    boxEl.style.height = rect.height + "px";
  }

  function setSelecting(on) {
    selecting = !!on;
    document.documentElement.style.cursor = selecting ? "crosshair" : "";
    if (!selecting) {
      hovered = null;
      drawBox(null);
    }
    if (panelEl) panelEl.style.display = "none";
    refreshToolbar();
  }

  function refreshToolbar() {
    if (!shadow) return;
    var btn = shadow.querySelector("[data-vega-select]");
    if (btn) {
      btn.textContent = selecting ? "取消选择" : "选择元素";
      btn.style.background = selecting ? "#2563eb" : "#111827";
      btn.style.color = "#fff";
    }
    if (toolbarCountEl) {
      toolbarCountEl.textContent = pending.length ? "待发送 " + pending.length + " 条" : "";
    }
    if (sendBtn) sendBtn.disabled = pending.length === 0;
    if (pendingListEl) {
      pendingListEl.innerHTML = "";
      pending.forEach(function (a, i) {
        var chip = h("div", {
          style: {
            display: "flex", alignItems: "center", gap: "6px", padding: "3px 6px",
            borderBottom: "1px solid #e5e7eb", fontSize: "12px", color: "#111827",
          },
        }, [
          h("span", { style: { flex: "1", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }, text: (a.route ? a.route + " · " : "") + (a.selector || a.tag || "元素") + (a.note ? " · " + a.note : "") }),
          h("button", {
            style: { border: "none", background: "transparent", color: "#dc2626", cursor: "pointer", fontSize: "12px" },
            text: "删除",
            onclick: function (e) {
              e.stopPropagation();
              pending.splice(i, 1);
              savePending();
              refreshToolbar();
            },
          }),
        ]);
        pendingListEl.appendChild(chip);
      });
    }
  }

  function showPanel(el, ann) {
    currentEl = el;
    if (!panelEl) return;
    panelEl.innerHTML = "";
    var noteInput = h("textarea", {
      placeholder: "说明希望怎么改（例如：这个按钮不应该放在这，放到标题右侧）",
      rows: "3",
      style: {
        width: "100%", boxSizing: "border-box", resize: "vertical", border: "1px solid #d1d5db",
        borderRadius: "6px", padding: "6px 8px", fontSize: "13px", fontFamily: "inherit",
      },
    });
    noteInput.value = ann.note || "";
    var shotBox = h("input", { type: "checkbox" });
    shotBox.checked = true;
    var statusText = h("span", { style: { fontSize: "12px", color: "#6b7280" }, text: "" });

    var addBtn = h("button", {
      text: "加入批注",
      style: {
        background: "#2563eb", color: "#fff", border: "none", borderRadius: "6px",
        padding: "5px 10px", fontSize: "13px", cursor: "pointer",
      },
      onclick: async function (e) {
        e.stopPropagation();
        var note = noteInput.value.trim();
        if (!note) {
          noteInput.focus();
          statusText.textContent = "请先填写批注说明";
          return;
        }
        var item = Object.assign({}, ann, { note: note });
        if (shotBox.checked) {
          statusText.textContent = "正在截取元素截图…";
          try {
            var data = await captureScreenshot(el);
            if (data) item.screenshot_data = data;
          } catch (err) {
            /* 截图失败不阻塞批注 */
          }
        }
        pending.push(item);
        savePending();
        refreshToolbar();
        panelEl.style.display = "none";
        currentEl = null;
        hovered = null;
        drawBox(null);
        // 保持选择模式：连续点选下一个元素，无需重新点「选择元素」
      },
    });
    var closeBtn = h("button", {
      text: "关闭",
      style: { background: "#f3f4f6", color: "#111827", border: "none", borderRadius: "6px", padding: "5px 10px", fontSize: "13px", cursor: "pointer" },
      onclick: function (e) {
        e.stopPropagation();
        panelEl.style.display = "none";
        currentEl = null;
      },
    });

    panelEl.appendChild(h("div", {
      style: { fontWeight: "600", fontSize: "13px", marginBottom: "4px", color: "#111827" },
      text: "元素批注：" + (ann.tag || "") + (ann.text ? "「" + ann.text.slice(0, 30) + "」" : ""),
    }));
    panelEl.appendChild(h("div", {
      style: { fontSize: "11px", color: "#6b7280", marginBottom: "6px", wordBreak: "break-all" },
      text: ann.selector || "",
    }));
    panelEl.appendChild(noteInput);
    panelEl.appendChild(h("label", {
      style: { display: "flex", alignItems: "center", gap: "6px", fontSize: "12px", color: "#374151", margin: "6px 0" },
    }, [shotBox, "附带元素截图（由预览端生成并上传）"]));
    panelEl.appendChild(h("div", { style: { display: "flex", alignItems: "center", gap: "8px" } }, [addBtn, closeBtn, statusText]));

    var r = el.getBoundingClientRect();
    panelEl.style.maxHeight = "";
    panelEl.style.overflowY = "";
    panelEl.style.left = "8px";
    panelEl.style.top = "8px";
    panelEl.style.display = "block";
    var maxH = Math.max(80, window.innerHeight - 16);
    if (panelEl.offsetHeight > maxH) {
      panelEl.style.maxHeight = maxH + "px";
      panelEl.style.overflowY = "auto";
    }
    var ph = panelEl.offsetHeight;
    var left = Math.max(8, Math.min(r.left, window.innerWidth - panelEl.offsetWidth - 8));
    var top = r.bottom + 8;
    if (top + ph > window.innerHeight - 8) top = r.top - ph - 8;
    if (top < 8) top = Math.max(8, window.innerHeight - ph - 8);
    panelEl.style.left = left + "px";
    panelEl.style.top = top + "px";
    setTimeout(function () { noteInput.focus(); }, 0);
  }

  function onClick(ev) {
    if (!selecting) return;
    if (overlayHost && (ev.target === overlayHost || overlayHost.contains(ev.target))) return;
    var el = ev.target;
    if (!(el instanceof Element)) return;
    if (el.closest && el.closest("[data-vega-toolbar-root]")) return;
    ev.preventDefault();
    ev.stopPropagation();
    selectElement(el);
  }

  function selectElement(el) {
    var ann = collect(el);
    drawBox(el.getBoundingClientRect());
    showPanel(el, ann);
  }

  function onMove(ev) {
    if (!selecting || panelEl && panelEl.style.display === "block") return;
    var el = ev.target;
    if (!(el instanceof Element)) return;
    if (el.closest && el.closest("[data-vega-toolbar-root]")) return;
    if (el === hovered) return;
    hovered = el;
    drawBox(el.getBoundingClientRect());
  }

  function sendToVega() {
    if (!pending.length) return;
    if (!WEB_ORIGIN) {
      // 没有配置 web origin 时不发送，避免 postMessage("*") 泄漏页面内容
      console.warn("[vega-annotate] missing web_origin, annotations not sent");
      return;
    }
    var msg = {
      source: "vega-fine-tune",
      type: "annotations",
      thread_id: CFG.thread_id,
      system_id: CFG.system_id,
      route: currentRoute(),
      url: window.location.href,
      annotations: pending.slice(),
    };
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(msg, WEB_ORIGIN);
    } else if (window.opener) {
      window.opener.postMessage(msg, WEB_ORIGIN);
    }
    pending = [];
    savePending();
    refreshToolbar();
  }

  function postRoute() {
    if (!WEB_ORIGIN) return;
    var target = window.parent && window.parent !== window ? window.parent : window.opener;
    if (!target) return;
    target.postMessage(
      {
        source: "vega-fine-tune",
        type: "route",
        thread_id: CFG.thread_id,
        system_id: CFG.system_id,
        route: currentRoute(),
        url: window.location.href,
      },
      WEB_ORIGIN,
    );
  }

  function onRouteChange() {
    if (panelEl) panelEl.style.display = "none";
    currentEl = null;
    hovered = null;
    drawBox(null);
    postRoute();
  }

  function navigateTo(route) {
    if (typeof route !== "string") return;
    var r = route.trim();
    if (!r || /[\\\s]/.test(r)) return;
    if (r === "/") {
      window.location.hash = "#/";
    } else if (r.indexOf("#/") === 0) {
      window.location.hash = r;
    } else if (r.charAt(0) === "/" && r.charAt(1) !== "/") {
      window.location.assign(r);
    }
  }

  function listenForParent() {
    window.addEventListener("message", function (ev) {
      if (window.parent === window || ev.source !== window.parent) return;
      if (WEB_ORIGIN && ev.origin !== WEB_ORIGIN) return;
      var d = ev.data;
      if (!d || d.source !== "vega-fine-tune") return;
      if (CFG.thread_id != null && d.thread_id != null && String(d.thread_id) !== String(CFG.thread_id)) return;
      if (d.type === "route-request") {
        postRoute();
      } else if (d.type === "navigate") {
        navigateTo(d.route);
      } else if (d.type === "back") {
        window.history.back();
      }
    });
  }

  function hookHistory() {
    ["pushState", "replaceState"].forEach(function (name) {
      var orig = window.history[name];
      if (typeof orig !== "function" || orig.__vegaWrapped) return;
      var wrapped = function () {
        var ret = orig.apply(this, arguments);
        setTimeout(onRouteChange, 0);
        return ret;
      };
      wrapped.__vegaWrapped = true;
      window.history[name] = wrapped;
    });
    window.addEventListener("popstate", onRouteChange);
    window.addEventListener("hashchange", onRouteChange);
    window.addEventListener("load", onRouteChange);
  }

  function buildUi() {
    overlayHost = document.createElement("div");
    overlayHost.setAttribute("data-vega-toolbar-root", "1");
    overlayHost.style.cssText =
      "position:fixed;inset:0;z-index:2147483647;pointer-events:none;font-family:system-ui,-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;";
    document.documentElement.appendChild(overlayHost);
    shadow = overlayHost.attachShadow({ mode: "open" });

    var style = document.createElement("style");
    style.textContent = [
      ".vega-toolbar{position:fixed;right:16px;bottom:16px;pointer-events:auto;background:#fff;border:1px solid #e5e7eb;border-radius:10px;box-shadow:0 8px 24px rgba(0,0,0,.16);padding:8px;display:flex;flex-direction:column;gap:6px;width:260px;font-size:13px;color:#111827;}",
      ".vega-toolbar .row{display:flex;align-items:center;gap:6px;}",
      ".vega-toolbar button{font-family:inherit;}",
      ".vega-panel{position:fixed;pointer-events:auto;display:none;width:320px;background:#fff;border:1px solid #d1d5db;border-radius:10px;box-shadow:0 10px 30px rgba(0,0,0,.18);padding:10px;z-index:2147483647;}",
      ".vega-hover{position:fixed;pointer-events:none;display:none;border:2px solid #2563eb;background:rgba(37,99,235,.08);border-radius:2px;z-index:2147483646;}",
    ].join("");
    shadow.appendChild(style);

    boxEl = h("div", { class: "vega-hover" });
    shadow.appendChild(boxEl);

    var selectBtn = h("button", {
      "data-vega-select": "1",
      text: "选择元素",
      style: {
        background: "#111827", color: "#fff", border: "none", borderRadius: "6px",
        padding: "6px 10px", fontSize: "13px", cursor: "pointer", flex: "1",
      },
      onclick: function (e) {
        e.stopPropagation();
        setSelecting(!selecting);
      },
    });
    sendBtn = h("button", {
      text: "添加到会话",
      disabled: "disabled",
      style: {
        background: "#10b981", color: "#fff", border: "none", borderRadius: "6px",
        padding: "6px 10px", fontSize: "13px", cursor: "pointer",
      },
      onclick: function (e) {
        e.stopPropagation();
        sendToVega();
      },
    });
    toolbarCountEl = h("span", { style: { fontSize: "12px", color: "#6b7280" } });
    pendingListEl = h("div", { style: { maxHeight: "120px", overflow: "auto", border: "1px solid #e5e7eb", borderRadius: "6px" } });
    var toolbar = h("div", { class: "vega-toolbar" }, [
      h("div", { style: { fontWeight: "600", fontSize: "12px", color: "#374151" }, text: "经纬人工调整批注 · 前端" }),
      h("div", { class: "row" }, [selectBtn, sendBtn]),
      toolbarCountEl,
      pendingListEl,
    ]);
    shadow.appendChild(toolbar);

    panelEl = h("div", { class: "vega-panel" });
    shadow.appendChild(panelEl);
    refreshToolbar();
  }

  function boot() {
    loadPending();
    buildUi();
    listenForParent();
    hookHistory();
    postRoute();
    document.addEventListener("mousemove", onMove, true);
    document.addEventListener("click", onClick, true);
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        if (panelEl) panelEl.style.display = "none";
        setSelecting(false);
      }
    }, true);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
