# CityQuery AI 本机运行手册

在包含 `scripts/ai_research.py` 的 AI 工作树根目录执行。需要 Linux 或 WSL2、Bash、Python 3.12、uv、Node 24 和 npm。建议使用 Linux 文件系统并保留执行位和符号链接。项目不会改 Windows、WSL、代理、Docker 上下文、端口转发或开机设置。

## 首次准备与日常使用

1. 保留已有 `.local`。新机先带齐代码和锁文件，执行 `./init-local` 安装项目依赖。它会执行 `uv sync --locked` 和 `npm --prefix frontend ci`，后者会重建 node_modules。日常启动不会安装依赖。
2. 有现成研究数据时用 `bash scripts/research.sh db` 离线验证。空工作树按[恢复指南](BACKUP_AND_RESTORE.md)恢复、选择版本。启动不会初始化数据、下载 311 或执行迁移。
3. 让后端从安全的终端环境继承 `DEEPSEEK_API_KEY`。保持 `CITYQUERY_AI_URL` 未设置。不要把密钥放在命令行、代码、前端变量或日志中。AI 启动不读取课程版 `.env`，缺少密钥会停止。打开网页、健康检查与启动不会请求模型。发送问题可能产生多次付费请求，observe 模式没有总费用上限。
4. 执行 `./start-local` 后访问 [CityQuery AI](http://127.0.0.1:18733/)。Windows 通常可直接用此地址。进程留在 WSL 中，关闭 WSL 或重启电脑后重新执行。没有新增守护服务或公网转发。

|命令|行为|
|---|---|
|`./start-local`|核对运行时与锁文件，验证数据、构建和端口，启动单个后台进程。重复执行复用同一健康实例。|
|`./status-local`|显示监听地址、PID、Git 与源码摘要、数据路径、Agent 配置、数据库和日志位置。主服务未就绪时退出非零。|
|`./logs-local` 或 `./logs-local --errors`|最近 60 条事件或错误，只读当前及前一个日志。|
|`./restart-local`|先检查配置、数据并准备构建，随后协作式停止、重启并验收。进程内调查会话会丢失。|
|`./stop-local`|只请求本工作树的应用退出。重复停止安全。|
|`bash scripts/research.sh data-status`|查看磁盘已接受的版本。当前运行版本见[数据状态](http://127.0.0.1:18733/#/data-status)。|
|`./backup-local`|停应用后备份 AI 与在运行的项目 PostgreSQL，详见[恢复指南](BACKUP_AND_RESTORE.md)。|

`bash scripts/research.sh start|stop|restart` 中的三个子命令均转交新入口，启动改为后台运行。仍可用 `bash scripts/research.sh restart adaptive`，或指定 `deepseek-flash` / `deepseek-v4-pro` 及原有推理级别。模型密钥轮换后显式重启。新入口不记录密钥指纹。数据维护继续按[分来源手册](research/data.md)执行，需要另行批准的采集预算。

### 两套数据库

研究版固定 `CITYQUERY_RESEARCH=1`，通过 SQLAlchemy 只读连接经校验的 DuckDB 和各参考库。它与原课程库有不同覆盖范围。原课程 PostgreSQL 在项目 Docker 卷中独立保存。默认启动和停止都让它保持原状。需要同时管理时才用 `./start-local --with-postgres`、`./restart-local --with-postgres` 和 `./stop-local --with-postgres`。前两者复用或启动已有实例并验证，重启应用时不重启健康数据库。停止会拒绝有其他客户端的实例。应用启动失败时保留独立数据库。

仅接受本机 Docker、Compose 项目 `nyc311-platform`、服务 `db`、网络 `nyc311-platform_default`、卷 `nyc311-platform_pgdata` 挂到 `/var/lib/postgresql/data`，仅 `127.0.0.1:15439` 映射至 5432。通过已验证容器 ID 和容器内 psql 只读检查 nyc311、PostGIS、版本、关键表和索引。没有容器、卷、PG_VERSION 或版本不匹配时停止，绝不自动补建。保留原有 Compose 文件和实际机器上的忽略覆盖文件。不要对 AI 工作树运行课程版的 Compose 初始化步骤。课程版单独使用原工作树的 `.env`，不要复制到这里。

## 开发模式

稳定版把 React 研究版构建载入内存。构建输入、输出指纹及公开资源图均通过才复用。普通课程构建或损坏的 dist 会在下次启动前重建。修改前后端后运行 `./restart-local`。服务器绑定监听套接字，记录 PID、Linux 启动时刻和代码目录，使用原有随机停止令牌退出。管理命令用文件锁串行执行。应用健康检查分别验证 `/health`、首页、`/api/v1/ready`、`/api/v1/dataset` 与 `/api/v1/ai/capabilities`。配置就绪不证明供应商可用。

用两个终端启动热重载，分别 Ctrl+C 停止。Vite 使用相对 API 和现有开发代理。

```bash
# 终端一，研究 API，127.0.0.1:8000
./dev-local
# 终端二，http://127.0.0.1:5173/
env -u DEEPSEEK_API_KEY -u CITYQUERY_MTA_BUS_TIME_KEY -u NYC311_DB_PASSWORD CITYQUERY_RESEARCH=1 npm --prefix frontend run dev
```

开发与稳定进程可并行，只读共享选定研究数据。开发账本在 `.local/cityquery/dev`，开发请求也可能收费。`./status-local` 与 `./stop-local` 只管理稳定实例。与原有课程开发模式共用 8000/5173，二者不要同时占用。离线回归可在无密钥的终端运行。

```bash
unset DEEPSEEK_API_KEY CITYQUERY_MTA_BUS_TIME_KEY NYC311_DB_PASSWORD NYC311_TEST_DB NYC311_AI_READ_TEST CITYQUERY_RESEARCH CITYQUERY_RECORD_RECOVERY
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
npm --prefix frontend test
CITYQUERY_RESEARCH=1 npm --prefix frontend run build
```

pytest 默认不启用项目数据库集成，Agent 的测试账本和追踪进入各自临时目录。研究库只读专项需显式设置研究模式。不要把数据库集成开关写入日常 shell 配置。

## 故障处理

- 端口冲突先看 `ss -ltnp 'sport = :18733'`。未识别监听者不会被接管或终止。老前台实例请在原终端 Ctrl+C。异常退出且端口已释放时直接再次启动。
- 查看 `./logs-local --errors`。配置错误先检查环境变量是否存在，不要打印值。校验失败先用 `bash scripts/research.sh db` 确定失败阶段，检查路径和指针，必要时隔离恢复。另一个维护任务持锁时等它完成，不要删除锁。
- 依赖不符先检查 Node 主版本、uv 以及锁文件，再运行 `./init-local`。构建失败时从不含密钥的终端执行上面的研究版 build 命令。服务停止后仍无法启动时检查 `df -h .`、权限、可执行位和日志。
- PostgreSQL 异常时检查 `docker context show`、`docker ps -a`、`docker volume ls` 和端口归属。只在原来有配置的工作树用 `docker compose config --quiet`。不要打印展开配置、覆盖项目名、改连 5433/5432 或尝试空库。数据库升级需要另行审查、备份和隔离演练。
- 停服后可检查 `du -sh .pytest_cache .ruff_cache frontend/node_modules/.vite frontend/dist`。确认属于本项目、没有链接且无人使用后，可按需清理这四个生成目录。下次测试或构建会生成。不要清空 `.local`，不要运行 `git clean -fdx`、`docker compose down -v`、Docker prune 或删除任何数据库卷。
