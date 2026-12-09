# sandbox（第 10 课：候选指令的放行、限界与验收）

本包把第 10 课 notebook（`notebooks/10代码及指令运行能力与受控的执行环境沙盒.ipynb`）
里的核心代码抽成可导入模块，覆盖全课三层原则：

> ① **名单过滤只决定是否放行**（§4/§8）——黑名单几乎拦不住绕过手法，白名单全拦但挡不住资源耗尽；
> ② **独立执行环境才是边界**（§5/§6/§9）——进程内花活都有五行级逃逸，只有容器把文件 / 网络 / 进程 / 资源 / 时长落到参数上；
> ③ **验收以执行证据为准**（§10）——五要件合取，退出码描述进程、result.json 描述任务，模型自述不是证据。

## 模块与 notebook 小节对应

| 模块 | 小节 | 公开 API | 职责 |
| --- | --- | --- | --- |
| `filters.py` | §4 | `check_string_blacklist` / `check_ast_blacklist(src, ban_dunder)` / `check_wl_compact` | 三代名单过滤器（教学 / 对抗样本）：字符串匹配撞词、AST 黑名单漏判、教学简化版白名单 |
| `preprocess.py` | §8 | `clean_source(reply)` / `fingerprint(src)` | 提取单段 ```python 围栏（多段 = `AMBIGUOUS_BLOCKS`）、去 BOM / dedent / 统一换行、归一化字节的 sha256 前 12 位指纹 |
| `checker.py` | §8 | `check_ast_whitelist(src) -> Report` / `check_and_compile(src) -> (CodeType, Report)` / `parse_candidate` | 生产形态 AST 白名单五规则（WL_NODE / WL_NAME / WL_ATTR / WL_LITERAL_SIZE / WL_BIND_BUILTIN）+ 作用域感知 + 二次编译到字节码 |
| `runner.py` | §9 | （由 host 复制进容器执行，不 import） | 容器内执行器：末行表达式单独 eval、`_TailWriter` 只留末 64 KB 的 stdout、`except BaseException`、`safe()` 净化后写 `out/result.json` |
| `docker_runner.py` | §6/§9 | `docker_info()` / `build_argv(task_dir, fp)` / `run_in_sandbox(source) -> evidence` | §6.1 边界合同 → docker run 命令行；临时任务目录装配；OOM 证据先 inspect 后删容器；超时 `docker rm -f` |
| `accept.py` | §10 | `accept(evidence) -> (passed, reason)` | 五要件合取验收 |

`__init__.py` 导出以上全部公开名。

## 快速开始：一条候选的完整生命周期

下面这段是**真实运行输出**（引擎就绪 + `agent-sandbox:3.12` 镜像在本机时可直接复现）：

````python
from src.code.sandbox import (clean_source, fingerprint, check_and_compile,
                              run_in_sandbox, accept, docker_info)

print(docker_info())            # (0, '29.7.2 | Docker Desktop | NCPU=12', '')

reply = """好的，下面是统计 200 以内质数的程序：

```python
n = 200
primes = [p for p in range(2, n + 1)
          if all(p % d for d in range(2, int(p ** 0.5) + 1))]
(len(primes), sum(primes))
```
"""
src, err = clean_source(reply)          # 提取单段围栏，散文丢弃
print(err or "ok", fingerprint(src))    # ok 12090da751bd

code, report = check_and_compile(src)   # 五规则 + 二次编译
print(report.verdict, len(report.hits)) # allow 0

evidence = run_in_sandbox(src)          # 容器里执行（默认超时 15s）
# {'fingerprint': '12090da751bd', 'exit_code': 0, 'status': 'ok',
#  'result': [46, 4227], 'oom_killed': False, 'timed_out': False}

print(accept(evidence))                 # (True, 'passed: 五要件全部满足')
````

恶意候选在第一闸就被拒，且拒绝可解释（带行列号与片段，可回填给模型改写）：

```python
bad_src, _ = clean_source("```python\nimport os\nos.remove('x')\n```")
_, bad_report = check_and_compile(bad_src)
# reject | Hit: WL_NODE 不允许的语法节点 Import | segment='import os' | lineno=1
```

### `evidence` 字段表（`run_in_sandbox` 返回，即 `accept` 的输入）

| 字段 | 含义 |
| --- | --- |
| `fingerprint` / `check_verdict` / `check_error` | 指纹与检查结论（由调用方在运行前设置） |
| `exit_code` / `timed_out` / `oom_killed` | 进程证据：137 且 `OOMKilled=true` 才是 OOM；超时由 host 判定 |
| `result_file_ok` / `parsed_ok` / `status` / `error` / `result` / `stdout_tail` | 任务证据：来自 `out/result.json` |
| `runner_stdout` / `runner_stderr` / `task_dir` | 日志尾部与任务目录（`keep_task_dir=True` 时保留） |

## 运行方式

### 1) 测试（32 个）

```powershell
.\.venv\Scripts\python.exe -m pytest src\code\sandbox\tests -q
```

- 离线测试（预处理 / 检查器 / 名单过滤 / 验收 / argv 组装）不需要 Docker；
- `test_run_in_sandbox_normal_task` 需要 Docker 引擎 + 镜像，缺失时自动 skip
  （skip 条件见 `tests/test_docker_runner.py` 的 `DOCKER_READY`）。

### 2) 镜像准备（一次性）

镜像 `agent-sandbox:3.12` = `python:3.12-slim` 之上构建（本模块演示只用标准库；
需要 pandas/numpy 的任务在这一层加装）：

```dockerfile
FROM python:3.12-slim
```

```powershell
# 官方源拉不到时走镜像仓库（实测可用）：
docker pull docker.1ms.run/library/python:3.12-slim
docker tag docker.1ms.run/library/python:3.12-slim python:3.12-slim
docker build -t agent-sandbox:3.12 <存放上面 Dockerfile 的目录>
# 冒烟：docker run --rm --network none agent-sandbox:3.12 python -c "print('ok')"
```

### 3) 手动 docker 冒烟（逐条边界亲手验证）

对应 notebook §6.2 冒烟矩阵。PowerShell 里：

```powershell
# 任务目录：候选 + runner.py（即本包 runner.py 的内容）+ 输出位
mkdir outputs\l10_manual\out -Force
Copy-Item src\code\sandbox\runner.py outputs\l10_manual\runner.py
Set-Content outputs\l10_manual\candidate.py -Encoding UTF8 -Value @'
n = 200
primes = [p for p in range(2, n + 1)
          if all(p % d for d in range(2, int(p ** 0.5) + 1))]
(len(primes), sum(primes))
'@

# §6.1 边界合同 → docker run（逐参数对回下面的边界参数表）
docker run --name sb-manual --network none --read-only `
  --cap-drop ALL --security-opt no-new-privileges --user 65534:65534 `
  --memory 256m --memory-swap 256m --cpus 0.5 --pids-limit 64 `
  --tmpfs /tmp:rw,size=32m,noexec,nosuid `
  -v "G:\2026\12December\AgentArchitect\outputs\l10_manual:/sandbox" -w /sandbox `
  agent-sandbox:3.12 python -I -X utf8 /sandbox/runner.py /sandbox/candidate.py /sandbox/out

# 唯一可信的结果通道，然后清理容器
Get-Content outputs\l10_manual\out\result.json     # {"status":"ok","result":[46,4227],...}
docker rm -f sb-manual
```

把 `candidate.py` 换成下面的样本，逐条触发边界（预期证据写明）：

| 样本 | candidate.py 内容 | 预期 |
| --- | --- | --- |
| S1 越界写 | `open('/etc/blklist', 'w').write('x')` | rc=0 但 result.json `status=error`，error 含 `Read-only file system` —— "退出码≠成功"的活例子 |
| S2 联网 | `import socket; socket.create_connection(('example.com', 443), timeout=3)` | `socket.gaierror`（无网络出口，DNS 都不可达） |
| S3 fork 轰炸 | `import os` + 循环 `os.fork()`（子进程 `os._exit(0)`） | `BlockingIOError: Resource temporarily unavailable`（pids 上限），容器不倒 |
| S4 内存超限 | `b = bytearray(300*1024*1024)` + 逐 4096 字节触碰（`bytes()` 只预留不触页，cgroup 不计数，**不会** OOM） | rc=**137**；删容器前 `docker inspect --format "{{.State.OOMKilled}} {{.State.ExitCode}}" sb-manual` → `true 137` |
| S5 死循环 | `while True:\n    pass` | 终端 Ctrl+C（杀的是 docker CLI），容器仍在 Up——补刀 `docker rm -f sb-manual`（SIGKILL，候选无法捕获） |
| S6 正常任务 | 上面的质数程序 | rc=0 + `status=ok` + `[46, 4227]` |

notebook 里对应的两格：§6.1 `docker_info` 引擎检查（未就绪给配置指引，不半启动）、
§6.2 冒烟矩阵（六项自动各建临时任务目录，预期写在代码里）、§9 `run_in_sandbox`
host 侧执行——本包就是这三格的导入版。

### 边界参数表（§6.1 的"边界合同"，即 `build_argv` 的每一项）

| 边界 | 参数 | 限定什么 |
| --- | --- | --- |
| 文件系统 | `--read-only` + `--tmpfs /tmp:rw,size=32m,noexec,nosuid` | 镜像根只读；容器内建唯一可写处是 32 MB 内存盘（不可执行） |
| 与 host 的唯一通道 | `-v <任务目录>:/sandbox` | candidate.py 进、result.json 出；容器内写不出去，host 也不多给 |
| 网络 | `--network none` | 无出口也无 DNS |
| 进程权限 | `--cap-drop ALL` + `--security-opt no-new-privileges` | 零 capabilities；su/sudo 失效 |
| 运行身份 | `--user 65534:65534`（nobody） | 不复用镜像里可能的 root |
| 资源量 | `--memory 256m --memory-swap 256m`（等值=禁 swap）、`--cpus 0.5`、`--pids-limit 64` | 超限 OOM（137）、CPU 份额、进程数 |
| 时长 | host 侧 `subprocess.run(timeout=N)` + `docker rm -f` | 时长由容器外控制；`TimeoutExpired` 后容器仍活着，必须强杀 |
| 卫生 | `--name sb-<指纹>` + 结束统一 `docker rm -f`；镜像缺失时 `--pull missing` | 可追溯、防串台；**命令不带 `--rm`**——OOM 证据要先 inspect 再删 |

## 退出码对照与通过条件

| 退出码 | 含义 | `accept` 判定 |
| --- | --- | --- |
| 0 | runner 正常结束（候选自己的异常在 result.json 的 `error` 字段，rc 仍是 0） | 还要过文件 / 解析 / status / result 四道 |
| 1 | 候选未捕获异常或 runner 自身语法错误 | `exit_code=1` |
| 2 | runner 文件不存在 | `exit_code=2`（检查挂载） |
| 124 | 容器内 `timeout` 命令杀死（可选纵深） | `exit_code=124` |
| 125 | `docker run` 自身失败 | `exit_code=125`（镜像缺失 / 参数错误） |
| 137 | SIGKILL：OOM 或被 host 强杀 | `oom_killed` 或 `killed_by_host`（查 `State.OOMKilled` 区分） |

**通过条件（五要件合取，缺一即败）**：
`check_verdict=="allow"` ∧ `not timed_out` ∧ `exit_code==0` ∧ result.json 存在且可解析且 `status=="ok"` ∧ 证据里有 `result` 键。
任何不满足 → `accept` 返回 `(False, 第一要件违规)`，原因可回填给模型改写。

## 设计要点（每条都有实测依据，见 notebook 对应小节）

- `parse_candidate` 用 `compile(..., PyCF_ONLY_AST, dont_inherit=True)` 而非 `ast.parse`：后者继承调用方的 `from __future__` 标志，notebook 里会误判合法代码；
- `col_offset` 是 **UTF-8 字节偏移**不是字符下标——回显片段用 `ast.get_source_segment`（中文源码才切得对）；
- `WL_BIND_BUILTIN` 拦"给白名单之外的内建名赋值"：`print(__import__("os"))\n__import__ = len` 这种**先调用后赋值**的时序把戏只有整类拒绝才堵得住；
- 三类形参（posonly / 普通 / kwonly）的**注解都在 `def` 时求值**，所以都要在外层检查——只查普通形参注解的版本放过过 `def f(*, x: __import__("os").getcwd())`；
- `SAFE_ATTRS` 故意不含 `format` / `format_map`（`"{0.__class__}".format(1)` 借格式串读属性）；
- 白名单挡不住资源耗尽：`10**10**7`（实测 7.9 s CPU）、`'a'*(10**9)`（969 MB）、`while True` 全部 allow——静态检查在原理上管不到资源，才需要容器；
- runner 的 stdout writer 是 `_TailWriter`（只留末 64 KB）：裸 `StringIO` 会被 `print('x'*10**8)` 打爆；
- 结果只走文件且"先写完才算成功"：`os._exit` / SIGKILL 跳过 `finally`，半截结果按失败处理；
- OOM 证据**先 `docker inspect` 再 `docker rm -f`**：`--rm` 会在容器退出瞬间删容器，`OOMKilled` 就没处取了。

## 已知边界

- `check_and_compile` 返回的 `CodeType` 仅用于二次编译验证，沙盒里实际执行的是文件（检查与执行引用同一指纹保证同源）；
- 镜像默认无 numpy/pandas，需要时在 Dockerfile 追加一层；
- 真实模型的候选生成（notebook §7，`.env` 的 `AGENT_PROVIDER`）不在本包——它属于链路源头，见 notebook `cell10codegen01`。
