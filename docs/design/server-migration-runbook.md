# AI Hot Radar 服务器迁移作业手册

适用于旧机仍可登录、将服务迁到同规模香港主机。旧机现场数值见 [当前生产基线](../status/current/production-baseline.md)。旧机已不可登录时参见 [灾难恢复手册](disaster-restore-runbook.md)。

## 1. 锁定时间和迁移材料

- 确认旧机可用的截止时间和时区、当前域名解析权限及回滚窗口。核对 A、AAAA、TTL 和实际入口，记录切换前的旧记录。
- 保存完整 PostgreSQL 自定义格式转储和对应 SHA-256。分别在旧机和恢复使用的副本上核对 SHA-256、文件大小和 `pg_restore --list`。有旧机可用时，优先通过服务器间的加密连接传输，避免等本机下载完成。
- 单独保管现网 `infra/compose/.env` 和必要的运行覆盖项。保留用于解封数据库模型凭据的 `LLM_CREDENTIAL_MASTER_KEY`，以及订阅、数据库、内网和邮件相关配置。数据库导出、环境文件和登录凭据存于受控位置。
- 分别记录 checkout 和 Web、Core API、AI Service **实际运行**的镜像标签或摘要。备份任务、Redis、PostgreSQL 和 Caddy 也记录镜像及配置。若实际镜像有不同 SHA，在新机按实测版本锁定各服务，或先在新机单独验收一个统一的、已发布 SHA。
- 每天拉取任务的成功时间与数据库转储时间分别记录。主机持续运行时间用于排查重启，到期时间由云账户或卖家提供。

## 2. 准备新机，保留旧机服务

1. 比对主机指纹，配置部署公钥及独立部署账号。在新机安装 Docker、Compose，配置与旧机资源预算相符的 swap。核对 22、80、443 和防火墙，数据库及内部服务只在 Compose 网络使用。
2. 用最小权限凭据从 GitHub/GHCR 拉取目标提交和已发布镜像。先核对镜像与可用磁盘，预留数据库恢复、索引和至少一份新转储的空间。40 GiB 主机上及时检查镜像、Docker 日志及备份保留量。
3. 恢复生产配置并检查权限为 `0600`。标准 `infra/scripts/deploy-production.sh` 用同一个 `IMAGE_TAG` 拉取三个业务镜像，并要求该标签与 checkout SHA 一致。若要复现混用版本，用经验证的显式 Compose 覆盖锁定各服务镜像，再用同一套配置编排。
4. 公网 DNS 仍指向旧机。先只在新机启动 PostgreSQL，并确认目标库为空、版本与 pgvector 兼容；校验转储后恢复。

   ```sh
   archive=ai_hot_radar-YYYYMMDDTHHMMSSZ.dump  # 改为已校验的文件名
   docker compose --env-file infra/compose/.env -f infra/compose/docker-compose.prod.yml up -d --wait postgres
   docker compose --env-file infra/compose/.env -f infra/compose/docker-compose.prod.yml exec -T postgres \
     pg_restore -U ai_hot_radar -d ai_hot_radar --no-owner --exit-on-error "/backups/$archive"
   ```

5. 对照同一份转储的基线验收 Flyway、信源及游标、内容、活跃分块与向量维度、事件、报告、问答和订阅。用内部网络或受控端口检查 Web、Core API 和 AI Service 的就绪状态、只读页面、报告和问答历史。采集、报告和邮件等写入任务在正式切换前保持隔离。信源开关沿用数据库恢复出的运行状态，恢复访问受限信源另走正文回放与去重验收。

## 3. 正式切换与回滚

1. 在约定窗口暂停旧机写入（采集、加工、报告、邮件及公开问答写入），生成并校验最终转储。把最终转储恢复到新机的干净目标库，再复核关键行数与健康状态。将两台主机同时写入带来的数据分叉纳入回滚判断。
   切换前比较转储和旧机的 Flyway 版本。若仅可恢复较早的 V027 转储，在写入任务保持隔离时由相应版本的 Core API 应用 V028，核对升级结果和运行数据之后再切换。
2. 更新 DNS 到新机。开启公网入口并验证证书签发或已就绪的证书，从公网做 HTTPS smoke，确认域名解析、首页、资讯、报告和问答可用，再启用新机调度及写入任务。若公开证书必须等 DNS 生效后签发，切换窗口包含签发与验证时间。
3. 核验最新采集、入库、报告、问答引用、模型用量及各容器重启计数。验证 MiniMax 正常调用；用隔离步骤复核 DeepSeek 备用设置与额度控制。
4. 更新 Windows 拉取任务的旧机地址，核验新机公钥指纹。调整拉取时间或使用能够等待新转储完成的机制。至少一次检查下载后的 SHA-256、拉取退出码以及最近 7 份加 8、9、10 月各 1 份的本地留存情况。
5. 保留旧机及回滚记录，直到新机完成一轮生产采集、报告与备份周期。若切换失败则核对新机期间的新增写入，必要时先备份新机，再恢复旧 DNS 和旧机写入。过期无法保留旧机时，以最近一次验证过的数据库和配置为灾备材料。

新功能上线与换机分别验收。当前主分支包含尚未随旧机部署的变更，定时采集超时修复仍需验证 Linux 上生产 320 MiB 内存限制下的表现。
