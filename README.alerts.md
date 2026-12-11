# 纳指组合弹窗提醒

场内纳斯达克100 ETF 使用以下条件：

```text
IOPV溢价 < 5%
    或
（这只ETF日跌幅 > 3% 且 近5个交易日累计跌幅 > 5%）
```

三个阈值均为严格比较；恰好5%溢价、3%日跌或5%周跌不满足对应条件。日、周跌幅属于同一只场内ETF，不使用QQQ或纳斯达克指数跌幅替代；近5日为5个境内交易日，使用复权后的价格变化。参考值或历史行情缺失时，相应分支无效，不能把缺失当成0。

溢价公式为`(采集时场内价格 / IOPV - 1) × 100%`。这是独立的固定纳指提醒规则；旧配置中的标普阈值、单独日跌/周跌阈值，以及本地Web的5/10分钟设置不控制此规则。

行情每30分钟检查一次，以北京时间的境内交易时段为准：工作日09:30、10:00、10:30、11:00、11:30、13:00、13:30、14:00、14:30、15:00。节假日或来源没有更新到当天时，旧行情不能产生新的买入提醒。

弹窗不自动超时，不确认就保持显示；点击窗口关闭按钮或按Esc不代表确认。未确认时每30分钟把同一个窗口重新置前，避免堆积多个窗口。只有点击“确认收到”才记录收到并结束当前提醒。行情条件是否命中与确认状态分别保存，重复检查不会把确认状态清空。

确认后，同一只ETF持续命中不会再次弹出；明确恢复为不满足后，再命中才生成下一次提醒。缺行情不算恢复；未确认的历史触发也不会因条件恢复而自动取消。多个ETF合并展示，确认仅覆盖已经显示的提醒。待确认状态保存在`~/.local/share/qdii-etf-alert/nasdaq-combo.json`，弹窗故障日志在同目录的`nasdaq-popup.log`。

窗口按屏幕尺寸和显示密度设置初始大小；拖动调整窗口时，字号、行距、折行宽度和确认按钮同步调整。内容多时滚动阅读，不会为了塞满窗口而缩成小字。右上角提供“缩小／放大／重置”，也支持Ctrl加号、减号和0（macOS可用Command）；手动缩放在随后调整窗口时保留。字体从Tk实际可用的中文字体中选择，兼容旧Linux Tk的`'song ti'`／`'fangsong ti'`，避免默认小号位图字体造成中文重叠。

本功能只做提醒，不下单，也不执行“六个月到期补投”。六个月规则来自回测里的资金管理模型，提醒没有你的实际入金及购买记录，不能据此推测哪笔资金已经到期。历史回测使用滞后净值代理，当前ETF提醒使用可用的IOPV，二者的实际效果不应混同。

## 运行条件

- Python 3.10或更新版本，带Tkinter/Tcl/Tk。
- 已登录的图形桌面。后台纯SSH会话不能显示桌面弹窗。
- 可访问行情数据源的网络。

Linux发行版通常需要安装Tk包，例如Debian/Ubuntu的`python3-tk`，并在桌面终端中运行。使用Conda或其他Python时，要给**实际运行监控的那个解释器**安装Tk；系统Python的Tk包不会自动供其他解释器使用。

macOS需要自行安装带Tk的Python，不能假定系统自带可用的Python/Tk。使用Homebrew时安装匹配Python版本的`python-tk`包，或使用包含Tk的Python发行版。可以先运行`python3 -m tkinter`确认该解释器能显示窗口。

## 安装当前用户的定时任务

在已登录桌面的终端中，从项目目录运行：

```bash
python3 monitor.py install
```

安装记录当前Python解释器和项目的绝对路径，并在写入、启用定时任务前，使用这个解释器检查能否导入Tkinter。检查失败则返回错误，不启用任务。移动项目、更换Python或虚拟环境后，需要重新安装。不要使用`sudo`安装，否则会选错桌面用户。

安装只管理场内纳指提醒，不安装或修改本地Web服务，也不重装已有的场外额度任务。

Linux写入：

```text
~/.config/systemd/user/qdii-etf-alert.service
~/.config/systemd/user/qdii-etf-alert.timer
```

定时器显式使用`Asia/Shanghai`时区，并在用户管理器启动后15秒运行一次恢复入口，便于登录或重启后恢复尚未确认的提醒；非交易时段、非半小时时点不会因此额外采行情。安装时导入当前桌面实际存在的`DISPLAY`、`WAYLAND_DISPLAY`、`XAUTHORITY`和`DBUS_SESSION_BUS_ADDRESS`，没有硬编码显示器编号、用户ID或项目位置。服务使用`KillMode=process`，扫描进程结束后不会连带杀死等待确认的弹窗进程。

检查安装状态与采集日志：

```bash
systemctl --user status qdii-etf-alert.timer
journalctl --user -u qdii-etf-alert.service -n 50
```

macOS写入：

```text
~/Library/LaunchAgents/com.qdii-etf-alert.nasdaq.plist
~/Library/Logs/qdii-etf-alert/scheduler.log
~/Library/Logs/qdii-etf-alert/scheduler-error.log
```

LaunchAgent安装在当前登录用户的`gui/<UID>`域，并以`AbandonProcessGroup=true`保留扫描进程启动的独立持久弹窗。由于launchd的日历按Mac本机时区运行，任务每分钟调用一次轻量入口，再由监控程序按北京时间过滤，仅在半小时时点采集。这让Mac在其他时区时也能按境内市场时间检查，不会每分钟请求行情或新增弹窗。

检查macOS任务：

```bash
launchctl print "gui/$(id -u)/com.qdii-etf-alert.nasdaq"
```

安装、启动失败会返回错误，不把“文件已写入”冒充“任务已正常启用”。

## 测试范围

```bash
python3 -m unittest test_monitor_nasdaq test_nasdaq_alerts test_nasdaq_market test_desktop_popup test_popup_layout test_alert_schedule
```

定时模块测试渲染内容、含空格/特殊字符的路径、当前用户域、首次安装、旧任务替换、环境传递和失败返回，不会真的安装系统任务。Linux日历表达式另用`systemd-analyze calendar`校验。

在Linux环境中可以运行Linux图形集成测试；macOS的plist及launchctl调用以模拟测试验证，仍需要在真实Mac图形桌面上做运行验收。两种平台都要求Python具备Tk。
