#!/usr/bin/env bash
# 统一质量门禁。本地与 CI 跑同一份，不允许分叉。
# 用法：bash scripts/check.sh        （= all：快门禁 + test）
#       bash scripts/check.sh fast   （快门禁：lint|format|types|docs|layers|codemap|secrets，秒级）
#       bash scripts/check.sh test   （只有 pytest，并行；CI 的单条测试步骤跑它）
#       bash scripts/check.sh lint   （只跑某项：lint|format|types|test|docs|layers|codemap|secrets|build）
set -uo pipefail

FAILED=0
run() {
  local name="$1"; shift
  printf '\n=== %s ===\n' "$name"
  if "$@"; then
    printf '✅ %s\n' "$name"
  else
    printf '❌ %s\n' "$name"
    FAILED=1
  fi
}

gate_lint()   { uv run ruff check .; }
gate_format() { uv run ruff format --check .; }
gate_types()  { uv run mypy; }
# C07：pytest 并行。`--dist loadfile` 是**有意的**，不要改成 `load`：
#   loadfile 把「一个文件」整个放在同一个 worker 上，所以模块级状态、同目录夹具、
#   反向验证harness（`tests/test_reverse_checks.py` 按会话复制 src 副本）都保持串行语义；
#   `load` 会按用例切分，同文件内的顺序依赖会被打散——那会让"本来该红的用例"变绿。
#   实测（12 核）：300.49s → 102.4s（loadfile, -n auto）；`load` 更快（49s）但换走这条安全性。
gate_test()   { uv run pytest --cov --cov-report=term-missing -n auto --dist loadfile; }
# CI 把同一份测试拆成两个并行 job（见 ci.yml 的注释）：普通测试 33s、反向注入 125s，
# 串在一起就是 213s。两个目标合起来**等于** `test`，不是另一套语义：
#   test-core        = 除注入套件之外的全部（含覆盖率下限）
#   test-injections  = 只有注入套件（每条 copytree src/ + 起子进程，本身不吃覆盖率）
gate_test_core() { uv run pytest --cov --cov-report=term-missing -n auto --dist loadfile \
                     --ignore=tests/test_reverse_checks.py; }
# 注入套件**用 `--dist load`，全仓唯一一处**这样的选择，理由实测：
#   `--dist loadfile`（C07 定的全局默认）把"一个文件"整体交给一个 worker，而这个文件里
#   有 223 条测试 —— 于是在 12 核机器上也只有一个 worker 在跑，103s 一分不省。
#   改成 `--dist load`：同样的 223 条，35s（2.9×），且**全部通过**。
# 为什么这里安全：`patched_source` 是 **module 级** fixture，每个拿到本文件测试的 worker
# 各自 copytree 一份并各自在 finally 里还原，测试之间没有共享可变状态——C07 拒绝 `load`
# 是为了别的文件里的顺序依赖，不是这个文件。
gate_test_injections() { uv run pytest tests/test_reverse_checks.py \
                     -n auto --dist load --no-cov; }

# ---- CI 的两片版（本机仍用不拆的 `test` 与上面两个整块目标）-----------------------------
# 为什么按文件奇偶分：pytest 没有"按耗时均衡"的分片能力，而测试文件的耗时分布足够均匀；
# 按目录分会把最重的几个 test_rpc_*/test_u*_* 全塞进同一片。
_test_files() { git ls-files 'tests/test_*.py' | grep -v 'tests/test_reverse_checks.py' | sort; }

gate_test_shard() {
  local spec="${1:-1/1}" index count files
  index="${spec%%/*}"; count="${spec##*/}"
  files=$(_test_files | awk -v i="$index" -v n="$count" 'NR % n == i % n')
  # 片内不判覆盖率（半套测试必然低于 60%）：只产数据，floor 由 `coverage-floor` 合并后判。
  # shellcheck disable=SC2086
  uv run pytest --cov --cov-report= --cov-fail-under=0 -n auto --dist loadfile $files
}

# 合并各片的 .coverage.<n> 并判一次下限——与本地 `check.sh test` 同一标准。
# 下限**不在这里写死**：`coverage report` 自己读 pyproject 的 `[tool.coverage.report] fail_under`，
# 否则阈值会有两份真相（一处改了一处没改，门禁就会说谎）。
gate_coverage_floor() {
  command -v uv >/dev/null 2>&1 || { echo "SKIP coverage-floor：没有 uv"; return 0; }
  local dir="covdata"
  [ -d "$dir" ] || { echo "FAIL coverage-floor：找不到 $dir/（各片的 .coverage.<n> 没下载下来）"; return 1; }
  echo "covdata 里的数据文件："
  ls -la "$dir" || true
  # 空目录要让 combine 明确报错，而不是悄悄合并出 0% 再判 0% < 60%。
  if ! ls "$dir"/.coverage* >/dev/null 2>&1; then
    echo "FAIL coverage-floor：$dir/ 里没有 .coverage* 文件"
    return 1
  fi
  uv run python -m coverage combine "$dir" || return 1
  uv run python -m coverage report || return 1
}
# 文档门禁：相对链接 / 锚点 / #L 行号 / 模块行数表 / 页面 id 一致性（S4.5）
# 为什么单列一项：这些错 ruff/mypy/pytest 都不会报，只能靠人眼——而它每一刀都在发生
gate_docs() { uv run python scripts/gate-docs.py; }
# 层依赖门禁：只许向下 import + 新模块必须登记层（S4.5 结掉 06 U5）
gate_layers() { uv run python scripts/gate-layers.py; }
# 代码地图保鲜：src/ 或 tests/ 变了，docs/codemap/ 也必须变
gate_codemap() { bash scripts/gate-codemap.sh; }
# 打包冒烟：证明产物可安装可运行（与 CI 的 wheel 步骤一致）。慢，不在 all 里。
gate_build() {
  uv build || return 1
  local whl probe rc
  whl=$(ls -t dist/*.whl | head -1) || return 1
  probe=$(mktemp -d) || return 1
  uv venv --python 3.12 "$probe" || { rm -rf "$probe"; return 1; }
  uv pip install --python "$probe/bin/python" "$whl" || { rm -rf "$probe"; return 1; }
  "$probe/bin/postel-studio" version
  rc=$?
  rm -rf "$probe"
  return $rc
}
gate_secrets() {
  # 只拦真实凭据形态，不拦文档里描述扫描命令的文字
  local hits
  hits=$(git diff --cached -U0 2>/dev/null | grep -oE '(ghp_[A-Za-z0-9]{30,}|pypi-[A-Za-z0-9_-]{40,}|AKIA[0-9A-Z]{16})' || true)
  if [ -n "$hits" ]; then
    echo "发现疑似凭据（已脱敏）："
    echo "$hits" | sed -E 's/^(.{6}).*/\1…<REDACTED>/'
    return 1
  fi
  # 与 .env 中的真实值逐一比对，比正则更可靠
  if [ -f .env ]; then
    while IFS='=' read -r k v; do
      [ -n "${v:-}" ] || continue
      [ "${#v}" -gt 20 ] || continue
      if git diff --cached -U0 2>/dev/null | grep -qF -- "$v"; then
        echo "暂存内容包含 $k 的真实值"
        return 1
      fi
    done < .env
  fi
  echo "未发现凭据"
}

# U09-S11 · D29 对等门禁（**opt-in**）：跑全部切片验收 + 从 artefact 反推 260 行状态 +
# 截图 parity + reduced motion + 键盘路径 + 占位/mock 扫描。需要 node + Chrome +
# puppeteer-core + uv sync；缺任何一样都打印 SKIP 并以 0 退出（跳过不是失败），
# 所以它**不进** fast/all——CI 的 UI 车道单独跑它。
gate_parity() {
  if ! command -v node >/dev/null 2>&1; then
    echo "SKIP parity：node 不在 PATH 上（门禁脚本需要 node≥18）"
    return 0
  fi
  node tools/acceptance/u09_gate.mjs "$@"
}

# U09-S11 的 CI 车道：只跑**断言**那一半（全部验收脚本 + reduced motion + 键盘 + 静态门禁），
# 不跑截图 parity（像素比对依赖字体/DPR，机器敏感且慢）。CI 装 Chrome + puppeteer-core 后跑它。
gate_parity_assert() {
  if ! command -v node >/dev/null 2>&1; then
    echo "SKIP parity-assert：node 不在 PATH 上"
    return 0
  fi
  node tools/acceptance/u09_gate.mjs --static || return 1
  # q03_ui 也在扫描里：`u09_all.mjs` 用 `--no-budgets` 调它，超预算只打 `CHECK ⚠` 不判红
  # （共享 runner 的调度抖动会让 "50ms 长任务" 变成测机器而不是测代码；权威的性能守门是
  # `tests/test_perf_budgets.py`，仍在 check.sh all 里）。U09b §2。
  node tools/acceptance/u09_all.mjs || return 1
  node tools/acceptance/u09_motion.mjs || return 1
  node tools/acceptance/u09_keyboard.mjs || return 1
}

# CI 分片版：三份 runner 各跑一片（27 个脚本串行 437s 是旧结构唯一的长杆）。
# 一次性部分（静态门禁 + reduced motion + 键盘路径）只在第 1 片跑，避免三份 runner 重复。
gate_parity_shard() {
  if ! command -v node >/dev/null 2>&1; then
    echo "SKIP parity-shard：node 不在 PATH 上"
    return 0
  fi
  local spec="${1:-1/1}"
  node tools/acceptance/u09_all.mjs --shard "$spec" || return 1
}

# CI 的「一次性」车道：静态门禁（清单/artefact/占位/mock）+ reduced motion + 键盘路径。
# 它不随分片走——放进某一片会让那一片变成长杆（三片是并行跑的）。
gate_parity_once() {
  if ! command -v node >/dev/null 2>&1; then
    echo "SKIP parity-once：node 不在 PATH 上"
    return 0
  fi
  node tools/acceptance/u09_gate.mjs --static || return 1
  node tools/acceptance/u09_motion.mjs || return 1
  node tools/acceptance/u09_keyboard.mjs || return 1
}

# CI 分片版（2 核 runner 上「27 个脚本串行 = 437s」是唯一的长杆，见 ci.yml 的注释）：
#   bash scripts/check.sh parity-shard 1/3
# 第 1 片额外跑**一次性**的部分（静态门禁 + reduced motion + 键盘路径），其余片只跑自己的
# 脚本，避免三份 runner 重复做同一件事。本地要"全跑一遍"仍用 `parity-assert`。
gate_parity_shard() {
  if ! command -v node >/dev/null 2>&1; then
    echo "SKIP parity-shard：node 不在 PATH 上"
    return 0
  fi
  local spec="${1:-1/1}"
  local index="${spec%%/*}"
  if [ "$index" = "1" ]; then
    node tools/acceptance/u09_gate.mjs --static || return 1
  fi
  node tools/acceptance/u09_all.mjs --shard "$spec" || return 1
  if [ "$index" = "1" ]; then
    node tools/acceptance/u09_motion.mjs || return 1
    node tools/acceptance/u09_keyboard.mjs || return 1
  fi
}

run_fast() {
  run "lint"   gate_lint
  run "format" gate_format
  run "types"  gate_types
  run "docs"   gate_docs
  run "layers" gate_layers
  run "codemap" gate_codemap
  run "secrets" gate_secrets
}

case "${1:-all}" in
  lint)   run "lint"   gate_lint ;;
  format) run "format" gate_format ;;
  types)  run "types"  gate_types ;;
  test)   run "test"   gate_test ;;
  # 与 test 等价、但拆成两半——给 CI 的两个并行 job 用（本地 `all` 仍走 test）。
  test-core)       run "test-core"       gate_test_core ;;
  test-injections) run "test-injections" gate_test_injections ;;
  # CI 专用：按文件奇偶拆两片 + 合并后判覆盖率下限（本地 all 仍走 test）。
  test-shard)      run "test-shard"      gate_test_shard "${2:-1/1}" ;;
  coverage-floor)  run "coverage-floor"  gate_coverage_floor ;;
  docs)    run "docs"    gate_docs ;;
  layers)  run "layers"  gate_layers ;;
  secrets) run "secrets" gate_secrets ;;
  codemap) run "codemap" gate_codemap ;;
  build)   run "build"   gate_build ;;
  # 对等门禁（D29）：显式 opt-in，绝不进 all。
  parity)  run "parity"  gate_parity ;;
  # CI 的 UI 车道（断言半；无截图）。同样不进 all。
  parity-assert) run "parity-assert" gate_parity_assert ;;
  # CI 的分片车道：`parity-shard 1/3` … `3/3`，三份 runner 并行跑完 27 个脚本。
  parity-shard) run "parity-shard" gate_parity_shard "${2:-1/1}" ;;
  parity-once)  run "parity-once"  gate_parity_once ;;
  # 快门禁：秒级、不跑 pytest。迭代时用它；收尾前跑一次 all。
  fast)    run_fast ;;
  all)
    run_fast
    run "test"   gate_test
    ;;
  *) echo "未知目标：$1" >&2; exit 2 ;;
esac

if [ "$FAILED" -ne 0 ]; then
  printf '\n质量门禁未通过\n' >&2
  exit 1
fi
printf '\n质量门禁全部通过\n'
