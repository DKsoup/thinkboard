# ThinkBoard 协作约定

先读 ROADMAP.md 和 README.md。面向 Linux ThinkPad X230 实现原生 BLE HOGP，保留 CLI 体验、既有键位、小红点和纯系统蓝牙接收。Node 负责分发，Python 负责运行。不要在接收端安装过滤驱动。

- bin/thinkboard.cjs 提供无第三方依赖的 CLI，处理预检、安装清单、事务恢复和用户服务。share/access.py 只处理固定设备和系统路径。不得自动提权、放开全局写权限或修改登录脚本。安装生命周期不得写系统配置。
- share/hogp-kbd.py 使用 PyGObject、Gio、GLib 和 BlueZ。优先确保本机输入可恢复。键盘和小红点报告值均为 8 字节，线上值不含 Report ID。订阅不提供对端身份。连接有歧义时禁止转发。禁止输出原始报告、口令、设备标识和按键内容。
- share/hogp-display.py 在专用 tty2 用 curses 绘制，主题切换及返回前台必须先设置背景再全屏重画。状态通过会话总线 org.x230.Hogp 读取。
- Python 用四空格和 snake_case，CommonJS 用两空格和 camelCase。输入事件路径不得增加固定吞键延迟。禁止把设备日志、个人路径和现场测试工具写入仓库。
- 使用 dev 基线，功能走 feature/*，修复走 bugfix/*，通过测试与 PR 后经 release/* 到 main。禁在 main 直接开发。先执行 npm run build，再 npm test、npm run test:engine、npm run bundle。修改发布文件必须重建 checksums.json。出包名单由 package.json 与 scripts/pack.cjs 核对。
- 只有明确获准的独立测试机和空闲窗口可以执行真实 setup、按键、切换、解绑和重启。优先在模拟设备和私有总线上验收。不得干预正在提供输入的机器。源码仓库为 DKsoup/thinkboard，默认开发分支为 dev。RC 的 package.json 保持 private，未经明确授权不得推送、发布 npm 或创建正式发行版。保留 org.x230.Hogp 和蓝牙配对名称 ThinkPad X230，旧服务和旧配置仅用于冲突检测。
