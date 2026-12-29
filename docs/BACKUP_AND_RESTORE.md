# 数据存储、备份与恢复

## 需要保留的内容

`backend/app/local_paths.py` 统一解析数据目录。默认沿用工作树内 Git 忽略的 `.local` 原件，保留已验证数据的权限、名称、回退版本和相对路径。指定 `CITYQUERY_DATA_DIR` 可以临时覆盖选择，使用工作树相对或绝对路径，必须在本项目真实 `.local` 下并避开保留目录。优先级为显式变量、`.local/cityquery/store` 中选用的版本名、原位置。不支持软链接跳转或任意系统路径。以下表内的研究数据路径相对于选中的根目录。

|资产|位置与保留方式|
|---|---|
|311 原始、处理、查询|`phase2e/311` 下有字典、来源元数据、按版原始 CSV、月度 Parquet、控制、空间匹配、legacy 和只读 research.duckdb。保留 accepted.json 指针、版内回执以及数据，一起备份。|
|参考数据|`ai/{hpd,acs,acs1,acs-geo,weather,weather-extra,weather-versions,market,fmr,safmr,rent-geo}` 中的原件、回执、SQLite、当前版和前版。HPD 与楼栋共用一份库。|
|交通与地图|`ai/{transit,transit-history,pedestrian}` 的原始材料、路由与步行索引、DuckDB、SQLite、可执行求解器，`atlas/base` 的两层底图与 `phase3b-geo/verified.json` 地图验证。实况仅按需查询和短时缓存。|
|地点、检索、知识|`ai/places`、`ai/phase2c/geo`、`ai/refinement/{discovery,streets}`。小型公共地标、审查过的行政边界、证据与工具定义随源码。没有独立向量服务。|
|Agent 与用户状态|`ai/autonomous/usage-v2.jsonl` 与 `runs.jsonl` 是追加式计量与脱敏追踪。保留白名单历史账本。服务端调查工作区只在内存，最多 128 项，约两小时失效。语言偏好在浏览器。未发现需要单独搬迁的用户账号、持久会话或反馈库。|
|课程 PostgreSQL|容器之外的独立命名卷 `nyc311-platform_pgdata`，逻辑备份单独保存。勿复制运行中的物理目录。旧课程工作树的 `.local/scale-2025` 采集档案由原工作树保管，未并入 AI 数据备份。|

固定在工作树的 `.local/cityquery` 存放控制锁、实例和构建摘要、切换记录、开发账本以及 `logs/local.log`。操作日志按 512 KiB 轮转，另留三份，不记请求正文、查询或凭据。随机停止令牌沿用 `.local/ai/server`。可重建依赖、dist、测试目录、浏览器截图、历史实验回执、开发日志、密钥和环境配置不在默认备份范围。历史研究记录仍原地保存，若要复现既往实验还需单独保留对应私有材料。账本不自动截断。

## 本机备份

暂停维护、其他写入者和交互式查询，在应用根目录执行。使用 `./stop-local` 让课程库保持运行。

```bash
./stop-local
./backup-local
./start-local
```

备份入口使用维护锁，拒绝活动的稳定服务。默认包含经过身份核验的 PostgreSQL 逻辑转储。无需课程库的机器或两次全备之间可用 `./backup-local --files-only`。每次全备都会重新运行 pg_dump。文件按 SHA-256 压缩去重，不和原件硬链接。恢复所需内容如下。

- 保存整个 `.local/backups/`，包括 `objects/`、`postgres/*.dump`、`<64位摘要>.json`。清单记录版本、计数、文件长度、权限、校验和及非敏感运行信息。请另行保存命令打印的可信摘要。多个清单共享对象，不能凭日期直接删除对象。
- 备份前留足空间，文件恢复还需要至少一份未压缩数据的空间。失败时不会发布成功清单。计划停机时做完整恢复演练。只接受自己保管、来源可信的备份，转储包含 SQL，交通数据包含可执行文件。校验和用于检测损坏，无法独立认证来源。
- 同一 WSL 虚拟盘上的备份只能用于本地恢复。当前没有异机副本或定时备份。灾备需按数据许可和项目保管规则，另行批准后保存到独立设备上受控、加密的项目私有存储，在目标设备再次验证。不要在 Git、网盘共享、公共文件、聊天或浏览器中传递原件、位置和商业数据。

## 恢复与迁移

恢复总是指定一个不存在的新目标。命令没有覆盖正式数据的选项。下面用 `key` 代指打印的完整摘要，`recovered1` 是自选新名字。

```bash
read -r -p 'Trusted manifest SHA-256: ' key
./restore-local "$key" --target recovered1
./stop-local
unset CITYQUERY_DATA_DIR
./data-local select recovered1
./start-local
./status-local
```

文件在隔离暂存区逐个解压并验证大小、权限和摘要，然后重新盘点。发布到 `.local/stores/recovered1` 之后还要通过真实应用的只读数据检查，并与清单比较。单独执行恢复不切换应用。语义检查失败时保留未激活目录供诊断。路径名仅接受 1–64 位 ASCII 字母、数字、下划线及连字符，首位字母或数字，`original` 表示原根。选择前会再次验证并记录旧选择。若原件仍在，回退使用 `./stop-local`、`./data-local select original`、`./start-local`。切换后产生的新账本留在各自目录，回退不会合并记录。指针损坏时可显式用 `CITYQUERY_DATA_DIR=.local ./start-local` 复查原件。

需要重新组织已有原件时，先停应用再执行。一般无需迁移。

```bash
./data-local migrate copy1
./data-local migrate copy1 --apply
./data-local select copy1
./start-local
```

第一行只盘点。第二行执行文件备份、隔离恢复、校验并在 `.local/cityquery/migration-*.json` 写报告。第三行才切换。历史选择保存在 `switch-*.json`。不要把 `.local` 根整体删除，里面也有控制状态和备份。当前不提供自动删除旧数据的功能。确需移除某个独立复制目录时，先核对活动路径、回退依赖和备份，停应用后另行决定。

### 演练 PostgreSQL 恢复

原项目库健康且有富余容量时可执行 `./restore-local "$key" --postgres-test`。脚本核验摘要、容器和卷，在该项目卷新建 `nyc311_m1_test_<随机串>`，单事务恢复，核对扩展、版本、关键表计数、结构与索引摘要和样例查询。也能与 `--target` 同时执行。这两个目标分别验证，任一步失败都不会把应用切到副本。命令保留测试库，记录它的名字，避免反复创建。仅经核实无其他用途的自建测试库才可交给管理员回收。禁止对 nyc311 运行 clean、drop 或 reset。

### 换机

1. 在兼容的 Linux/WSL2 x86-64 主机准备 Bash、uv、Python 3.12、Node 24 和 npm。保留 Linux 可执行位和本项目的启动链接。交通版本包含本地编译的 route-scan，异构主机需另行构建并重新验收。
2. 按[研究版说明](../README.md)克隆研究分支，记录所用提交和备份清单的版本。公开仓库包含源码和锁文件。私有数据、凭据和历史实验记录必须分开管理。只在授权范围内迁移兼容的数据备份。

3. 在新项目根执行 `./init-local`。通过授权的私有渠道将整个备份目录放在项目 `.local/backups`，使用上面的 `--target`、`select` 完成恢复，重新配置后端环境密钥并启动。无需带入旧 PID、锁、venv 或 node_modules。
4. AI 应用不依赖旧课程 PostgreSQL。若还需重建独立课程库，必须由管理员在**全新隔离环境**按原 Compose 项目、回环地址和命名卷建立兼容 PostgreSQL 16、PostGIS 3.7 以及 nyc311_local 角色，确认目标为空并核验转储后，用 pg_restore 恢复到空 nyc311。现有模板若已安装 PostGIS，要先在隔离环境核对扩展兼容性。使用 `./status-local` 和清单快照复验。自动入口不会创建空生产库或替换现有库。此新机步骤尚未在另一台机器实测。
