'use strict'

// Read the invoking shell's locale once. Never persist it in the install profile.
function detectLanguage(env) {
  if (env.THINKBOARD_ZH_BETA !== '1') return 'en'
  const locale = [env.THINKBOARD_LANG, env.LC_ALL, env.LC_MESSAGES, env.LANGUAGE, env.LANG]
    .map(value => value?.trim()).find(Boolean) || 'en'
  const primary = locale.split(':', 1)[0].trim()
  return /^zh(?:$|[-_.@])/i.test(primary) ? 'zh' : 'en'
}

const language = detectLanguage(process.env)
const select = (en, zh) => language === 'zh' ? zh : en

const commands = [
  ['doctor [--adapter hci0]', 'Check system, Bluetooth, devices and conflicts', '只读检查系统、蓝牙、输入设备和配置冲突'],
  ['status', 'Show installation, service state and mode', '查看安装版本、服务状态和当前模式'],
  ['setup [--dry-run]', 'Check and install or update. Use --dry-run to preview.', '检查并安装或更新。加 --dry-run 仅预览变更。'],
  ['  --adapter hci0', 'Select an adapter if more than one is present', '有多个蓝牙适配器时必须指定'],
  ['  --host AA:BB:…', 'Use a bonded host, or omit to pair with ThinkVantage', '指定已绑定的主机，省略时双击 ThinkVantage 配对'],
  ['  --boot', 'Allow the user service to start before login', '允许用户服务在登录前启动'],
  ['  --dedicated', 'Use tty2 and mute audio. May force desktop logout.', '使用 tty2 并静音。切换时可能强制注销桌面。'],
  ['  --one-seat', 'Disable Bluetooth seat monitoring and BLE MIDI', '关闭当前用户的蓝牙座席监控和 BLE MIDI'],
  ['stop', 'Stop the service and release local input devices', '停止服务并释放本机输入设备'],
  ['forget-host', 'Forget the automatic receiver after stop. Keep bonds.', '停止服务后忘记自动记录的主机，保留蓝牙绑定'],
  ['start', 'Start the installed service in normal mode', '以普通模式启动已安装的服务'],
  ['recover', 'Recover from an interrupted setup or uninstall', '恢复中断的安装或卸载'],
  ['uninstall [--dry-run]', 'Remove managed settings and keep Bluetooth bonds', '撤销本工具管理的配置，保留蓝牙绑定'],
  ['-v, --version', 'Print the version', '显示版本号'],
  ['-h, --help', 'Show this help', '显示帮助']
]

function help(version) {
  return [
    'ThinkBoard  ' + version + '  • Linux / ThinkPad X230',
    select('Usage: thinkboard <command> [options]', '用法：thinkboard <命令> [选项]'),
    '',
    ...commands.map(([command,en,zh]) => '  ' + command.padEnd(26) + select(en,zh)),
    '',
    select('Chinese (Beta, off by default): set THINKBOARD_ZH_BETA=1 to follow your locale. Add THINKBOARD_LANG=zh to force Chinese.',
           '中文显示（Beta）已开启。设置 THINKBOARD_ZH_BETA=0 可恢复默认英文。')
  ].join('\n')
}

// Keep each translation beside its English text. Substitutions are literal.
const messages = {
  invalidCommand: ['Invalid command. See --help.', '命令无效，请查看 --help。'],
  unknownOption: ['Unknown option {0}. See --help.', '未知选项 {0}，请查看 --help。'],
  invalidOption: ['Invalid or missing value for {0}. See --help.', '选项 {0} 缺少参数或参数无效，请查看 --help。'],
  unsupported: ['This command does not support --{0}.', '该命令不支持 --{0}。'],
  badAdapter: ['Invalid adapter. Use a name such as hci0.', '适配器格式错误，请使用 hci0 这样的名称。'],
  badHost: ['Invalid host address. Use six pairs of hexadecimal digits separated by colons.', '主机地址格式错误，请使用六组以冒号分隔的两位十六进制数。'],
  commandFailed: ['{0} failed. Check dependencies, permissions and system services.', '{0} 执行失败，请检查依赖、权限或系统服务。'],
  helperChanged: ['The system setup helper failed its integrity check.', '权限模块校验失败。'],
  stopUnknown: ['Cannot confirm service ownership. Check systemctl --user cat thinkboard.service using a spare keyboard or SSH.', '无法确认服务归属。请通过备用键盘或 SSH 运行 systemctl --user cat thinkboard.service 核对。'],
  pinned: ['Explicit --host selection. Uninstall and set up again to change it.', '已通过 --host 指定主机。请卸载服务后重新配置。'],
  stopFirst: ['Return to normal mode and run thinkboard stop first.', '请先回到普通模式并运行 thinkboard stop。'],
  forgotten: ['Automatic receiver cleared. Bluetooth bonds were kept. Run thinkboard start to pair again.', '已清除自动记录的主机，保留蓝牙绑定。运行 thinkboard start 后重新配对。'],
  systemFiles: ['Managed system files are missing or changed. Check the udev rules and system units before proceeding.', '系统受管文件缺失或已更改。请检查 udev 规则和系统服务。'],
  conflict: ['Another service uses this name. Operation cancelled.', '存在其他同名服务，已取消操作。'],
  busy: ['The service is busy or its mode is unknown. Return to normal mode first.', '服务正在使用或无法确认普通模式，请先恢复本机输入。'],
  user: ['Regular account with the default home and configuration directories', '使用普通账户和默认的主目录及配置目录'],
  manager: ['systemd user manager', 'systemd 用户管理器'],
  adapter: ['Bluetooth adapter {0}', '蓝牙适配器 {0}'],
  chooseAdapter: ['Select a Bluetooth adapter with --adapter', '请用 --adapter 指定蓝牙适配器'],
  power: ['Bluetooth powered on', '蓝牙已开启'],
  advertising: ['LE advertising', '低功耗蓝牙广播'],
  gatt: ['GATT server support', 'GATT 服务端支持'],
  bonded: ['Receiver bonded', '接收端已绑定'],
  permission: [' (permission required)', '（需要授权）'],
  dedicatedDeps: ['Dedicated display and audio dependencies', '专用状态屏和音频依赖'],
  tty: ['tty2 is available and unmodified', 'tty2 空闲且未定制'],
  legacy: ['No conflicting services or settings. Existing installations are protected.', '无旧版服务或配置冲突。已有安装不会被覆盖。'],
  integrity: ['Rebuild the package. The integrity check failed for {0}.', '发行文件 {0} 校验失败，请重新构建。'],
  unknownPath: ['Unrecognized installation path.', '未知的安装路径。'],
  symlink: ['Refusing to overwrite the symbolic link {0}.', '拒绝改写符号链接 {0}。'],
  corrupt: ['Installation state is invalid.', '安装状态损坏。'],
  version: ['Installed version {0}', '安装版本 {0}'],
  unmanaged: ['ThinkBoard was not installed by this CLI.', 'ThinkBoard 未由此 CLI 安装。'],
  service: ['Service', '服务'],
  unavailable: ['unavailable', '不可用'],
  mode: ['Mode', '模式'],
  unknown: ['unknown', '未知'],
  pending: ['An operation was interrupted. Run thinkboard recover first.', '有未完成的操作，请先运行 thinkboard recover。'],
  preflight: ['Preflight checks failed. No changes were made.', '预检未通过，未作更改。'],
  noRecovery: ['Nothing to recover.', '无待恢复的变更。'],
  recovered: ['Restored the previous configuration.', '已恢复原有配置。'],
  missing: ['No installation managed by this CLI was found.', '未找到由此 CLI 管理的安装。'],
  change: ['Uninstall the current configuration before changing hardware or setup options.', '切换硬件或安装选项前，请先卸载旧配置。'],
  preserve: ['Operation cancelled to preserve an existing or modified file at {0}.', '已停止操作，保留已有或被修改的文件 {0}。'],
  unchanged: ['Managed files are unchanged. Skipped restart. Use thinkboard status to check the running service.', '受管文件未变，已跳过重启。运行 thinkboard status 查看服务运行状态。'],
  remove: ['Remove managed files and revoke device access', '移除本工具管理的文件并撤销设备授权'],
  install: ['Install the user service and engine in normal mode', '安装用户服务及引擎，启动时保持普通模式'],
  permissions: ['This affects three built-in input devices and a dedicated udev rule. Login scripts and getty stay unchanged.', '涉及三个内置输入设备及专用 udev 规则。不会修改 getty 或登录脚本。'],
  dedicated: ['Dedicated mode uses tty2, hotkeys and backlight controls. Save your work. Entering this mode can force desktop logout after 3 seconds.', '专用模式使用 tty2、热键和背光控制。请先保存工作，进入时可能在 3 秒后强制注销桌面。'],
  boot: ['Manage systemd lingering for this account to allow startup before login.', '管理当前账户的 systemd linger 设置，允许登录前启动。'],
  oneSeat: ['Changes to Bluetooth audio policy and BLE MIDI take effect at the next login.', '蓝牙音频策略和 BLE MIDI 设置将在下次登录时生效。'],
  notNormal: ['The service did not enter normal mode.', '服务未能进入普通模式。'],
  rollback: ['{0}\nRecovery failed. {1}\nFix the problem and run thinkboard recover.', '{0}\n恢复未完成。{1}\n请修正后运行 thinkboard recover。'],
  removed: ['Uninstalled. Bluetooth bonds were preserved.', '已卸载，蓝牙绑定已保留。'],
  ready: ['Ready. Double-press ThinkVantage to pair, or press once to switch modes.', '已就绪。双击 ThinkVantage 配对，单按切换模式。'],
  edited: ['Keeping the manually edited file at {0}.', '保留手动修改的文件 {0}。'],
  linux: ['Run this command on a ThinkPad X230 running Linux.', '请在运行 Linux 的 ThinkPad X230 上操作。'],
  root: ['Run as a regular user. Do not run the CLI with sudo.', '请使用普通账户，不要用 sudo 运行整个 CLI。'],
  fsError: ['File operation failed ({0}) {1}', '文件操作失败（{0}）{1}'],
  badJson: ['Unable to read a JSON configuration file. Check the installation and recovery files.', '无法读取 JSON 配置，请检查安装文件和恢复记录。']
}

function t(key, ...args) {
  return select(...messages[key]).replace(/\{(\d+)\}/g, (_, i) => args[i])
}

function describe(error) {
  if (error instanceof SyntaxError) return t('badJson')
  if (error.syscall && error.code) return t('fsError',error.code,error.path || error.syscall)
  return error.message
}

module.exports = {detectLanguage,language,help,t,describe}
