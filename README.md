# 多 VPS 集群一键批量安装与巡检控制台 (VPS Cluster Manager)

> 🚀 **统一配置与个性化定制兼备的高效集群管理工具**。专为多台海外 VPS、NAT 受限主机、纯净 Alpine 机器设计，一键批量部署 Sing-box 核心王牌协议（VLESS-Reality / Hysteria 2 / TUIC v5 / AnyTLS / Snell v6 / Cloudflare Argo `VLESS + XHTTP + H3 + stream-up`），并无缝与 **[sb-install-plus](https://github.com/kzhx666/sb-install-plus)**、**[cf-node-manager-plus](https://github.com/kzhx666/cf-node-manager-plus)** 订阅平台及 **[Komari](https://github.com/komari-monitor/komari)** 探针形成全自动闭环生态。

---

## 🆕 最新版本核心升级

- ☁️ **Cloudflare Argo 隧道支持 `XHTTP + H3 + stream-up`**：全局与单机均可自由选择 `VLESS + XHTTP + H3 + stream-up`（默认推荐）、`XHTTP-H3 + WS 全协议同开` 或 `经典 VLESS+Trojan WS 0-RTT`，并支持 `stream-up` / `auto` / `packet-up` / `stream-one` 模式与批量升级 Xray-Argo 核心；
- 🔗 **节点实时预览与面板中转兜底推送**：每台 VPS 卡片新增「🔗 节点」预览弹窗，一键复制单条 URI、全部链接、Mihomo YAML；部署或推送时自动携带 Komari 探针 UUID、流量上限与到期日元数据，若 VPS 无法直连订阅面板（如纯 IPv6 机或内网部署）自动切换**集群面板中转补推**；
- 🔄 **三项目一键生态联动同步 (`/api/ecosystem/sync`)**：一键将 Komari 探针地址/API Key、本集群面板跳转入口及全集群健康/国内探活/送中/到期状态同步至 `cf-node-manager-plus`；
- ⚡ **并发巡检与批量国内探活加速**：全网巡检与定时巡检升级为多线程并发，批量国内探活改为单 SSH 会话分片探测（10x 提速），并新增国内探活探针 UI 配置表单；
- 🧪 **AI & 流媒体解锁检测增强**：一站式检测 OpenAI (ChatGPT)、Claude、Google Gemini、YouTube Premium、Netflix、TikTok 解锁状态；
- 🛠️ **前端稳定性修复**：补全手动匹配 Komari 探针弹窗逻辑，修复按钮重复绑定事件导致的重复提交问题。

---

## ✨ 核心亮点与痛点解决

### 1. 统一策略配置 vs 单机个性化区分
- **全局统一设置（免重复输入）**：
  - 节点管理平台 URL 与 Token (`PUSH_URL`, `PUSH_TOKEN`)，安装后自动同步；
  - Cloudflare API 令牌 (`CF_DNS_TOKEN`)，用于所有指定域名的主机通过 DNS-01 自动化申请证书；
  - 默认三合一协议开关、默认 SSH 用户/端口、安装脚本源、并发控制。
- **单机个性化设置（精准定制）**：
  - 每台 VPS 独立的 IP、SSH 端口、密码或私钥；
  - 主节点独立订阅名称 (`TAG_MAIN`) 与 Argo 独立订阅名称 (`TAG_ARGO`)；
  - 专属 TLS 域名 (`domain`) 与专属 Argo 隧道 Token/域名。

### 2. NAT VPS 受限端口池智能规划
- 针对 NAT 主机仅分配 20 个或更少端口的场景：
  - 只需输入端口范围（例如 `10020-10039`）；
  - 控制台自动严格按序分配：`Reality=10020`, `TUIC=10021`, `Hy2=10022`；
  - 剩余端口（`10023-10039`）自动作为 Hysteria 2 端口跳跃池；若剩余端口不足 3 个，自动关闭跳跃，杜绝端口冲突！

### 3. DNS-01 域名证书自动化（无视 80 端口关闭）
- 传统 Standalone 申请证书需监听 80 端口，在 NAT VPS 或 80 端口被封的主机上必定失败；
- 本系统在全局配置一次 Cloudflare Token，VPS 只需填入域名，即可全自动通过 Cloudflare API 完成 DNS-01 验证，即使 NAT VPS 也能 100% 成功颁发 Let's Encrypt 证书！

### 4. 纯 IPv6 独轮车 VPS 自动注入 NAT64 / DNS64
- 无独立 IPv4 地址的 Pure IPv6 VPS 无法直接访问 GitHub、IPv4 源服务器或管理面板；
- 控制台在环境检测阶段自动探测 IPv4 连通性，对于 IPv6-Only 主机自动注入知名稳定 DNS64 解析服务（如 Hetzner / Trex），打通 IPv4 流量出口，无缝拉取 GitHub 脚本与官方二进制文件。

### 5. 极低内存 (128M / 256M / 512M) 自动挂载 1GB Swapfile
- 小内存 VPS 编译或并发下载解压时极易被 Linux OOM Killer 杀掉；
- 部署流水线自动识别物理内存 `< 1GB` 且未开启 Swap 的机器，自动安全创建并启用 1GB `/swapfile` 并写入 `/etc/fstab`，确保 Sing-box 与脚本平稳运行不闪退。

### 6. 甲骨文 / AWS 等云原生自带防火墙自动清障
- Oracle Cloud、AWS 镜像预置严格的 `iptables` / `ip6tables` REJECT 或 DROP 规则，导致即使安全组放行端口仍无法连通；
- 系统在环境自举中自动清理系统内阻碍入站流量的 DROP/REJECT 规则，并将默认 INPUT 策略设为 ACCEPT；部署前先执行端口占用排查，避免同端口冲突。

### 7. BBRv3 / BBR + fq 拥塞控制深度适配与持久化
- 优先探测并激活最新的 BBRv3（如高版本 XanMod / 原生支持内核），若不支持则自动激活标准 BBR + fq；
- 规则固化至 `/etc/sysctl.d/99-bbr.conf`，彻底杜绝 cloud-init 覆盖或重启失效。

### 8. Reality 专属伪装域名 (SNI) 单机定制与测速优选
- 默认支持并发对国内友好 CDN 节点进行 TLS 1.3 握手时延测速优选；
- 支持为每台 VPS 单独指定专属伪装域名（例如 `swdist.apple.com`、`dl.google.com`），满足不同机房、不同阻断策略的灵活应对。

### 9. 最小化 Linux 与 Alpine 环境自举 & NTP 时钟校准
- 纯净机或 Alpine 镜像缺少 `curl`, `wget`, `jq`, `tar`, `bash` 等基础工具；
- 控制台在部署前自动执行底层自举脚本：
  - 兼容 `apk` (Alpine Linux)、`apt-get` (Debian/Ubuntu)、`dnf`/`yum` (CentOS/Alma/Rocky/Fedora)、`pacman` (Arch)；
  - 自动通过 `chrony` 或 `ntpdate` 执行 NTP 毫秒级对时（彻底避免 Reality 协议因时间偏差 >90s 导致客户端无法握手）；
  - 自动适配 Alpine 的 `openrc` 与标准系统的 `systemd`。

### 10. VPS 多选机制与底部悬浮批量操作栏
- **灵活多选自定义**：支持单选勾选、当前页全选、反向选择，满足对特定子集 VPS 进行批量调度的需求；
- **智能悬浮操作坞 (Floating Dock)**：勾选任意主机后，底部自动呼出半透明赛博悬浮操作栏，支持针对已选主机一键发起：
  - 🚀 并发批量部署 / 🩺 并发批量巡检
  - 🔄 重启 Sing-box 服务 / ⬆️ 升级核心 (支持AWG)
  - ☁️ 升级 CF 隧道 / 🚀 推送节点至订阅平台
  - ⚡ 刷新激活 BBR+fq / 🗑️ 彻底卸载清理

### 11. 🛡️ 企业级安全登录网关与防公网嗅探
- **密码鉴权全接口拦截**：
  - 首次运行自动引导进入安全初始化界面设定管理口令；所有敏感 API 接口（`/api/config`、`/api/deploy`、`/api/server/*` 等）未经身份验证均返回 401 拦截，严防公网未授权泄露集群主机 IP、密码、密钥；
  - 基于 HMAC-SHA256 签名 Cookie Session 与 Bearer Token 鉴权，支持 30 天免密登录。
- **防暴力破解 (Brute-Force Rate Limiting)**：
  - 针对同一 IP 连续 5 次输入错误密码自动进入冷却拉黑模式（锁定 60 秒），有效抵御互联网自动化弱口令爆破。
- **自定义管理路径与隐蔽模式 (Anti-Scanning Stealth Mode)**：
  - 支持自定义私密管理入口路径（如 `/my_secret_panel`）；
  - 开启「隐蔽模式」后，未授权直接访问根路径 `/` 返回无指纹的 404 Not Found，自动化端口扫描工具无法嗅探出后台存在，只有通过指定私密路径方可打开登录界面。
- **终端一键查改密码**：
  - 若遗忘管理口令，在服务器终端直接执行 `vps-cluster-manager passwd` 即可随时免密查看或快速重置密码。

### 11.1 一键彻底深度卸载（删除节点脚本安装的所有东西）
- 一键停止并禁用 `sing-box`、`cloudflared` (Argo)、`sb-hop` 等所有关联服务与进程；
- 彻底清理 `/usr/local/bin/sing-box`、`/usr/local/bin/sb`、`/usr/local/bin/cloudflared` 等所有二进制执行文件与软链接；
- 彻底删除 `/etc/sing-box` 配置与状态、`/etc/cloudflared` 隧道、SSL 证书、所有日志及 Crontab 计划任务；
- 彻底清除 `iptables` / `ip6tables` / `nftables` 中的端口跳跃重定向规则；
- 重置 VPS 在控制台中的状态为「⚪ 待部署」，面板和 VPS 均恢复初始干净状态。

### 12. 实时可视化终端抽屉与流媒体解锁检测
- 部署任务具备独立实时日志通道，前台黑色终端控制台自动逐行滚动展示远端构建日志；
- 一键集群健康巡检：Ping 延迟、Sing-box 进程、监听端口、Argo 状态；
- 一键流媒体与 AI 解锁测试：自动检测 ChatGPT、YouTube Premium、Netflix 解锁等级。

### 13. 🌐 WARP 分流一键装/卸载（彻底解决 IP 送中）
- **sing-box 精准分流（非全局代理）**：安装 WARP 后不再接管系统全局路由，仅在 sing-box 中注入 `warp-out` 出站，把 Google / YouTube / Gemini / NotebookLM / ChatGPT / Claude / Perplexity 等送中判定平台的域名走 WARP，其余流量与 SSH、Tailscale 全部走原生 IP；
- **与 Tailscale 完美共存**：WireGuard 配置采用 `Table=off` 手工路由，只给 WARP 源 IP（172.16.0.2）加策略路由（优先级 99），彻底规避 WARP 与 tailnet 的路由冲突；`rp_filter=2` 防失联；
- **自动刷 IP 至不送中**：安装时最多循环 10 次注册新 WARP 凭证，每次用四重判据检测出口是否被中国锁定（Google 跳转 / 移动端 UA / NotebookLM 地域限制 / YouTube 版权提示），命中即换 IP 重来；
- **Endpoint 自动轮换**：内置 6 个 Cloudflare WARP 入口，握手失败或出口异常时逐个切换，无需人工干预；
- **看门狗防失联**：每 30 秒检测 `warp=on`，连续 8 次失败自动降级关闭 WARP 接口并重置状态，避免长期离线；
- **一键彻底卸载**：点击「🗑️ 卸载WARP」自动停看门狗 → 关接口 → 清策略路由 → 从 sing-box 移除分流规则 → 删配置 → 关开机自启，全部恢复原生出口，校验失败自动回滚备份（`.bak.warp-uninstall`）；
- **送中检测双出口**：装了分流的机器，送中检测同时报告原生 IP 与 WARP 出口的区域判定，不会互相掩盖；
- **灵活配置**：全局可设默认 WARP 模式，单机可覆盖；支持批量装/卸载，后台任务实时日志轮询。

### 14. 📊 Komari 服务器探针深度集成（双向联动）
- **机器档案统一管理**：在面板为每台 VPS 维护价格、币种、账单周期、到期日、流量上限等档案信息；
- **一键加入探针**：点击「➕ 加入探针」自动完成 `创建探针节点 → 写入档案 → SSH 安装 komari-agent → 上线`，全程无需手动干预；
- **智能名称匹配 + 手动匹配**：面板机器与探针节点按名称自动关联，名称写法不一致时可用「🔗 手动匹配探针」自行选择；已存在的同名节点直接关联，绝不重复创建；
- **实时数据回显**：卡片直接展示探针采集的 CPU（含型号/核心数）、内存、磁盘（含已用/总量）、流量 SUM Limit 进度条（无限流量显示 ∞）、实时网速、负载/进程/连接数、在线时长；
- **档案以探针为真相源**：价格/到期等信息从探针自动同步到面板，到期剩余天数实时计算并分级提醒（≤7 天红 / ≤30 天橙）；
- **CN 可达与送中状态**：卡片徽章直接显示国内探活延迟、送中/未送中判定，与探针数据同屏呈现。

### 15. 🎨 现代化交互界面
- **亮/暗双主题**：一键切换（状态本地记忆），亮色清新简洁、暗色赛博玻璃，全组件适配；
- **毛玻璃卡片**：半透明背景 + 背景模糊 + 动态光斑，hover 轻微上浮；
- **信息密度自适应**：卡片分区展示、次要操作收进「详情▾」折叠菜单，名称/徽章/IP/系统标签整齐排列；
- **响应式布局**：窄屏自动压缩 header 与卡片，移动端友好；
- **专属网页图标**：内置 SVG/PNG/ICO 多格式 favicon。

---

## 🛠️ 快速启动（默认安装到 /opt 目录，端口 5001）

### 方式一：Linux 一键安装脚本（推荐，自动注册开机自启）

```bash
curl -fsSL https://raw.githubusercontent.com/kzhx666/vps-cluster-manager/main/install.sh | bash
```
> 安装完成后可直接使用快捷命令管理：`vps-cluster-manager start/stop/restart/status/logs/update/uninstall`。

### 方式二：Docker Compose（推荐）

```bash
mkdir -p /opt && cd /opt
git clone https://github.com/kzhx666/vps-cluster-manager.git
cd /opt/vps-cluster-manager
docker compose up -d --build
```
打开浏览器访问：`http://你的服务器IP:5001`

### 方式三：Python 原生直接运行

```bash
mkdir -p /opt && cd /opt
git clone https://github.com/kzhx666/vps-cluster-manager.git
cd /opt/vps-cluster-manager
pip install -r requirements.txt
python app.py
```
默认监听 `http://0.0.0.0:5001`（端口可通过环境变量 `PORT` 修改）。

---

## 🔄 一键更新与升级指南（保留所有已有 VPS 配置）

面板内置多重防丢失保障机制，无论通过以下哪种方式升级，所有已录入的 VPS 节点数据与全局设置均完好保留：

### 方法一：快捷管理命令（推荐，最简便）
如果此前使用一键脚本安装，直接在终端执行：
```bash
vps-cluster-manager update
```
系统将自动同步 GitHub 最新代码、安装新依赖并平滑重启服务。

### 方法二：手动单行命令更新（通用无损升级）
```bash
cd /opt/vps-cluster-manager && git fetch --all && git reset --hard origin/main && systemctl restart vps-cluster-manager
```

### 方法三：重新执行一键安装脚本（安全覆盖升级）
```bash
curl -fsSL https://raw.githubusercontent.com/kzhx666/vps-cluster-manager/main/install.sh | bash
```
> 🛡️ **永久配置安全保障**：系统在拉取代码前会自动将当前配置保存至独立系统级专用目录 `/etc/vps-cluster-manager/`（及 `/etc/vps-cluster-manager/backups/` 滚动快照库），升级完成后自动还原历史 VPS 节点，永不丢失！

### 方法四：Docker 容器升级
```bash
cd /opt/vps-cluster-manager && git pull && docker compose up -d --build
```

---

### 🛡️ 专属永久备份目录与历史数据找回
为了彻底杜绝更新导致 VPS 节点配置丢失，系统在底层构建了完全独立于 git 代码库的**永久系统级专用备份目录**：
- **永久主配置镜像**：`/etc/vps-cluster-manager/config.json`
- **永久时间戳滚动备份**：`/etc/vps-cluster-manager/backups/config_YYYYMMDD_HHMMSS.json`（保留最近 30 份全量快照）
- **系统级历史备份**：`/var/backups/vps-cluster-manager-config.json`
- **浏览器本地冷备份**：浏览器 `localStorage` 自动同步最新节点列表，若后端发生极端空配置时支持前端一键自动回填

如果需要手动还原任意历史备份，直接复制即可：
```bash
cp /etc/vps-cluster-manager/config.json /opt/vps-cluster-manager/data/config.json && systemctl restart vps-cluster-manager
```

## 📋 目录架构

```
vps-cluster-manager/
├── app.py                     # Flask 后端核心，多线程 SSH 部署引擎与 API
├── install.sh                 # Linux 一键安装与系统服务注册脚本 (默认装到 /opt)
├── requirements.txt           # Python 核心依赖 (Flask, paramiko, requests)
├── Dockerfile                 # 容器构建配置
├── docker-compose.yml         # 容器一键编排 (映射 5001 端口)
├── data/                      # 持久化存储目录
│   └── config.json            # 集群服务器凭据与全局策略
├── static/
│   ├── css/
│   │   ├── style.css          # 基础样式库（含主题系统与毛玻璃）
│   │   └── app-v2.css         # 前端实际加载的样式（破缓存版本）
│   ├── js/
│   │   ├── main.js            # 响应式交互、多选与实时终端日志轮询引擎
│   │   └── app-v2.js          # 前端实际加载的脚本（破缓存版本）
│   ├── favicon.svg/png/ico    # 多格式网页图标
├── templates/
│   ├── index.html             # 单页管理控制台（Komari 集成 / 双主题 / 毛玻璃）
│   └── login.html             # 安全登录网关
└── README.md                  # 项目使用与配置说明文档
```
> 🔒 `data/`（含服务器密码与全局配置）已加入 `.gitignore`，不会进入版本库；升级时配置由系统级备份目录自动保留。

---

## ⚙️ 批量导入格式与连通性测试

在控制台点击 **「批量导入」**，支持设置**统一名称前缀**（多台自动按 名称-1、名称-2 递增，单台直接使用该名称），并可在导入前点击 **「⚡ 连通性测试」** 并发测试 SSH 握手、延迟与系统类型：

```text
# 格式 1: IP:端口:用户:密码 (推荐，例如配合统一名称前缀)
1.2.3.4:22:root:MyPassword123
5.6.7.8:22022:root:NatPassword456

# 格式 2: 自定义名称:IP:端口:用户:密码 (单行指定独立别名)
香港CN2:1.2.3.4:22:root:MyPass123
哈基猫美区:5.6.7.8:22022:root:SecPass456

# 格式 3: IP:端口:用户:密码:自定义名称 (尾部指定名称)
1.2.3.4:22:root:MyPass123:日本软银

# 格式 4: IP:密码 (默认端口 22，用户 root)
2.3.4.5:RootPassword789

# 格式 5: 用户:密码@IP:端口
root:MyPassword123@1.2.3.4:22
```
> 💡 点击 **「连通性测试」** 可实时查看每台主机的 SSH 连通状态、网络时延 (ms) 及操作系统版本；测试完成后可选择 **「仅导入连通成功的主机」** 或 **「确认导入全部」**。

---

## 🤝 联动生态

- **[sb-install-plus](https://github.com/kzhx666/sb-install-plus)**: 极速单机与集群底层脚本，无缝兼容自动化静默安装与交互式菜单
- **[cf-node-manager-plus](https://github.com/kzhx666/cf-node-manager-plus)**: 现代化节点管理平台与订阅转换中心，支持优选域名智能匹配与探针流量联动
- **[Komari](https://github.com/komari-monitor/komari)**: 轻量级服务器探针，面板支持一键注册节点、自动安装 Agent、实时性能与流量数据双向回显（需在全局配置中填入 Komari 地址与 API Key）
