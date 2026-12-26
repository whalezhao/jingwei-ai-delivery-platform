# vega-api / vega-runner 同一基础层；compose 用 target 选 api / runner
# （直接 docker build 不带 --target 会落到最后的 runner 阶段）。
# 国内构建可传 --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
#
# 缓存分层：pydeps 只依赖 pyproject.toml / uv.lock；业务代码 COPY 都放到各自阶段
# 最末尾。这样改 api/vega 代码不会让 runner 的 apt/npm/jdtls 等重层缓存失效。
FROM python:3.12-slim AS pydeps
ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    UV_DEFAULT_INDEX=${PIP_INDEX_URL} \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_PROGRESS=1 \
    PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
ENV PATH="/app/.venv/bin:$PATH"

FROM pydeps AS api
COPY vega ./vega
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
EXPOSE 8000
# 部署提交号：remote.sh 构建时注入，部署后校验容器代码与提交一致（放最后，避免使前面层缓存失效）
ARG GIT_SHA=""
ENV VEGA_BUILD_SHA=${GIT_SHA}
# SSE 是无限流：不设优雅退出超时，SIGTERM 后会一直等旧连接
CMD ["uvicorn", "vega.main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "3"]

FROM pydeps AS runner-deps
ARG NPM_REGISTRY=https://registry.npmjs.org
ARG JDTLS_URL=https://download.eclipse.org/jdtls/snapshots/jdt-language-server-latest.tar.gz
ARG RTK_VERSION=1.4.0
ARG RTK_BASE_URL=https://github.com/rtk-ai/rtk/releases/download
# 基础镜像是 trixie 的 deb822 源，两段 URI 都含 deb.debian.org，一并换掉
ARG APT_MIRROR=deb.debian.org
# 释放版缓存放进 cache mount：即使上层失效重跑也复用下载；列表在 cache mount 里，
# 不会落入镜像层，因此不再 rm -rf /var/lib/apt/lists。
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && apt-get install -y --no-install-recommends -o Acquire::Retries=5 git jq ca-certificates curl \
      libxml2-utils maven \
      pandoc poppler-utils qpdf tesseract-ocr tesseract-ocr-eng \
      libreoffice-writer libreoffice-calc libreoffice-impress fonts-dejavu-core fonts-liberation
# python 镜像里没有 node：直接搬 node:24 的二进制与 npm，避免再叠一层发行版差异
# context-mode 2.2.25 依赖 node:sqlite，要求 Node >=24.15.0，不能用 node:22
COPY --from=node:24-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:24-bookworm-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
# jdtls 的 latest 快照要求 Java 25（bookworm 只有 17），且 spotless 需要 jdk.compiler：
# 从 temurin 搬完整 JDK 进 /opt/java/openjdk。
# 快照跟着最新 JDK 走，日后快照再抬高版本要求时这里会构建失败而不是静默降级。
COPY --from=eclipse-temurin:25-jdk-jammy /opt/java/openjdk /opt/java/openjdk
RUN --mount=type=cache,target=/root/.npm \
    ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && npm config set registry ${NPM_REGISTRY} \
 && npm install -g @anthropic-ai/claude-code@2.1.358 @ast-grep/cli typescript typescript-language-server pyright \
      docx pptxgenjs react-icons react react-dom sharp pnpm@10.4.1 \
      billion-context@0.1.219
RUN --mount=type=cache,target=/root/.cache/uv \
    uv tool install code-review-graph \
 && uv tool install serena-agent \
 && uv tool install pre-commit
RUN curl -fsSL "${JDTLS_URL}" -o /tmp/jdtls.tar.gz \
 && mkdir -p /opt/jdtls \
 && tar -xzf /tmp/jdtls.tar.gz -C /opt/jdtls \
 && rm /tmp/jdtls.tar.gz \
 && chmod +x /opt/jdtls/bin/jdtls \
 && ln -sf /opt/jdtls/bin/jdtls /usr/local/bin/jdtls
# document-skills（xlsx/docx/pptx/pdf）的 SKILL.md 写明依赖预装：Python 包装进 /app/.venv
# （PATH 默认 python）；npm 包已在上一行全局安装，NODE_PATH 让脚本 require 得到。
# 这批依赖不做构建期字节码编译（pydeps 阶段开了 UV_COMPILE_BYTECODE，慢速文件系统上
# compileall 会超时导致构建失败）；运行时 Python 会按需生成 .pyc。
RUN --mount=type=cache,target=/root/.cache/uv UV_COMPILE_BYTECODE=0 uv pip install --python /app/.venv/bin/python \
      openpyxl pandas "markitdown[docx]" mammoth python-pptx Pillow defusedxml lxml \
      pypdf pdfplumber pypdfium2 pytesseract pdf2image
# RTK：PreToolUse 钩子把常见 Bash 命令改写成 rtk 子命令，减少命令输出 token（仅开发任务启用，
# 见 api/runner-rtk-hook.sh）。release 的 musl 静态包按 buildx TARGETARCH 选择。
ARG TARGETARCH
RUN arch="${TARGETARCH:-$(dpkg --print-architecture)}" \
 && case "${arch}" in amd64) rtk_arch=x86_64 ;; arm64) rtk_arch=aarch64 ;; *) echo "unsupported arch ${arch}" >&2; exit 1 ;; esac \
 && curl -fsSL "${RTK_BASE_URL}/v${RTK_VERSION}/rtk-${rtk_arch}-unknown-linux-musl.tar.gz" -o /tmp/rtk.tar.gz \
 && tar -xzf /tmp/rtk.tar.gz -C /tmp rtk \
 && install -m 0755 /tmp/rtk /usr/local/bin/rtk \
 && rm /tmp/rtk /tmp/rtk.tar.gz \
 && rtk --version
# IS_SANDBOX：claude 以 root 跑 --dangerously-skip-permissions 时的放行开关（容器内即沙箱）
ENV JAVA_HOME=/opt/java/openjdk \
    PATH="/root/.local/bin:/opt/java/openjdk/bin:${PATH}" \
    NODE_PATH=/usr/local/lib/node_modules \
    CLAUDE_CONFIG_DIR=/root/.claude-vega \
    IS_SANDBOX=1
# claude 的 LSP 能力只从插件加载（settings.json 的 lspServers 运行时并不生效）。
# 官方 marketplace 走 GitHub，受限网络等环境连不上，所以只把这三个 LSP 插件与 context-mode 插件内置进镜像；
# anthropics 市场名是官方保留名，本地副本改名 vega-plugins。已有 claude-config 卷会遮住这里装的
# 插件，runner 启动时由 vega.runner._sync_context_mode_plugin 按卷状态幂等补装/启用。
COPY vendor/claude-plugins /opt/claude-plugins
# context-mode 以 tar.gz vendor（避免把第三方打包 JS 落进 git 与代码扫描），构建期解压后装进本地市场
RUN tar -xzf /opt/claude-plugins/plugins/context-mode.tar.gz -C /opt/claude-plugins/plugins \
 && rm /opt/claude-plugins/plugins/context-mode.tar.gz \
 && mkdir -p "$CLAUDE_CONFIG_DIR" \
 && claude plugin marketplace add /opt/claude-plugins \
 && claude plugin install pyright-lsp@vega-plugins \
 && claude plugin install typescript-lsp@vega-plugins \
 && claude plugin install jdtls-lsp@vega-plugins \
 && claude plugin install context-mode@vega-plugins
# EGM（elephant-goldfish-model，Apache-2.0）原样 vendor，只随 EGM 任务用 --plugin-dir 加载，
# 不装进 marketplace：普通开发/初审会话看不到这七个技能。升级换目录，见 vendor/egm/SOURCE.txt。
COPY vendor/egm /opt/egm
# Anthropic document-skills（Apache-2.0，见 vendor/document-skills/SOURCE.txt）原样 vendor。
# 不直接写进 $CLAUDE_CONFIG_DIR：那是持久卷，已有卷不会随镜像更新；runner 启动时由
# vega.runner._sync_document_skills 幂等同步到 $CLAUDE_CONFIG_DIR/skills/<name>/。
COPY vendor/document-skills /opt/document-skills
# 全局记忆：告诉 claude 这四个能力分别管什么（MCP 由 runner 启动时按 .env 合并进 .claude.json）。
# 内容在 api/runner-claude.md，改提示词改那个文件。镜像内放到 /opt 而不是 $CLAUDE_CONFIG_DIR：
# 后者是持久卷，只在首次创建时播种且会遮住镜像内文件；runner 启动时由
# vega.runner._sync_runner_prompt 幂等同步到 $CLAUDE_CONFIG_DIR/CLAUDE.md。
COPY runner-claude.md /opt/runner-claude.md
# RTK PreToolUse hook 包装脚本：只在开发任务启用，只读/评审阶段 no-op（不放宽白名单）。
# 与 runner-claude.md 同理放 /opt，runner 启动时由 vega.runner._sync_rtk_hook 合并进卷内 settings.json。
COPY --chmod=0755 runner-rtk-hook.sh /opt/runner-rtk-hook
# 只读阶段 PreToolUse hook 包装脚本：调用 vega.readonly_guard 统一判定 Bash 只读策略，
# 由 vega.runner._sync_readonly_hook 幂等合并进 settings.json（脚本内按 VEGA_READONLY_ACTIVE 门控）。
COPY --chmod=0755 runner-readonly-hook.sh /opt/runner-readonly-hook

FROM runner-deps AS runner
# 业务代码放最末尾：改 vega/ 只重跑最后这一层，上面的依赖层全部命中缓存。
COPY vega ./vega
# --inexact：保留 document-skills 通过 uv pip install 装进同一 venv 的额外 Python 包，
# 否则 uv sync 会把它们当多余包卸载。
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --inexact
# 部署提交号：remote.sh 构建时注入，部署后校验容器代码与提交一致（放最后，避免使前面层缓存失效）
ARG GIT_SHA=""
ENV VEGA_BUILD_SHA=${GIT_SHA}
CMD ["python", "-m", "vega.runner"]
