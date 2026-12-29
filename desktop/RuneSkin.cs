using System;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Shapes;
using System.Windows.Documents;
using System.Windows.Media.Imaging;
using Path=System.IO.Path;

internal sealed class SkinText {
    internal readonly TextBlock View;
    internal SkinText(TextBlock view) { View = view; }
    internal string Text { get { return View.Text; } set { View.Text = value; } }
}
internal sealed class SkinButton {
    internal readonly Button View;
    internal SkinButton(Button view) { View = view; }
    internal string Text { get { return (string)View.Content; } set { View.Content = value; } }
    internal bool Enabled { get { return View.IsEnabled; } set { View.IsEnabled = value; } }
    internal bool Visible { get { return View.Visibility == Visibility.Visible; } set { View.Visibility = value ? Visibility.Visible : Visibility.Collapsed; } }
}

// Native WPF client-settings surface based on the user-selected reference.
internal sealed partial class LeagueSkin {
    internal const string ProjectUrl = "https://github.com/JDangy/Hextech-ARAM-Cheat-Sheet";
    internal readonly FrameworkElement View;
    internal Grid ScaledSurface() {
        var canvas = new Grid();
        var zoom = new ScaleTransform();
        View.LayoutTransform = zoom;
        canvas.Children.Add(View);
        canvas.SizeChanged += delegate {
            // The parent reports logical units so WPF applies the monitor's DPI
            // exactly once. Layout and hit testing share the same transform.
            double factor = AssistantWindow.ContentScale(canvas.ActualWidth, canvas.ActualHeight);
            if (factor > 0 && zoom.ScaleX != factor) zoom.ScaleX = zoom.ScaleY = factor;
        };
        return canvas;
    }
    internal readonly SkinText Title, Description;
    internal readonly SkinButton Primary, Settings;
    internal readonly Button Close, Minimize;
    internal readonly Button CheckAppUpdate, OpenReleaseAction;
    internal readonly string VersionLabel;
    readonly System.Windows.Threading.DispatcherTimer dismissResult =
        new System.Windows.Threading.DispatcherTimer { Interval = TimeSpan.FromSeconds(10) };
    internal readonly Grid Caption;
    internal readonly System.Drawing.Icon AppIcon;
    readonly TextBlock ocrValue, ocrState;
    internal readonly Button NavStatus, NavOcr, OcrAction;
    internal readonly Button NavCardLayouts, NavPerformance;
    internal readonly Button NavChoiceLight;
    internal readonly Button NavGameBadge;
    internal readonly CheckBox RecommendationSound;
    readonly StackPanel gameBadgeView;
    internal readonly CheckBox PortraitOnCards, HoverBlueEdge, DraftRankFrame;
    internal readonly Slider DraftRankFrameWidth;
    readonly StackPanel choiceLightView;
    readonly TextBlock choiceLightStatus;
    internal readonly CheckBox PerfContinue;
    readonly StackPanel performanceView, perfRows, perfDetails, perfReading;
    readonly TextBlock perfSummary, perfCpu, perfRam;
    internal readonly Button NavAutoLaunch, AutoLaunchDetect;
    internal readonly CheckBox AutoLaunchToggle, AutoExitToggle;
    readonly StackPanel autoLaunchView;
    readonly TextBlock autoLaunchDetail, autoLaunchBinding;
    internal readonly CardLayoutsPage CardLayouts;
    readonly ScrollViewer ordinaryContent;
    readonly FrameworkElement cardLayoutsView;
    internal readonly CheckBox Pause;
    internal string CurrentPage { get; private set; }
    string currentState;
    readonly Ellipse signal1, signal2;
    readonly StackPanel statusView, ocrView;
    internal LeagueSkin() {
        using (var stream = System.Reflection.Assembly.GetExecutingAssembly().GetManifestResourceStream("Rune.skin.xaml")) {
            if (stream == null) throw new InvalidOperationException("界面资源缺失，请重新获取完整程序。");
            View = (FrameworkElement)XamlReader.Load(stream);
        }
        TextElement.SetFontFamily(View,UiFamily());
        var version = (TextBlock)View.FindName("AssistantVersion");
        var release = (AssemblyInformationalVersionAttribute)Attribute.GetCustomAttribute(
            typeof(LeagueSkin).Assembly, typeof(AssemblyInformationalVersionAttribute));
        if (release == null) version.Visibility = Visibility.Collapsed;
        else version.Text = VersionLabel = release.InformationalVersion;
        CheckAppUpdate = Button("CheckAppUpdate");
        dismissResult.Tick += delegate { dismissResult.Stop(); Text("AppUpdateResult").Text = ""; };
        Button("StarGitHub").Click += delegate {
            if (!OpenRepository()) UpdateMessage("无法打开浏览器，请检查默认浏览器设置。");
        };
        OpenReleaseAction = Button("OpenRelease");
        Title = Text("Title"); Description = Text("Description");
        Primary = new SkinButton(Button("Primary")); Settings = new SkinButton(Button("Settings"));
        Close = Button("Close"); Minimize = Button("Minimize");
        Caption = (Grid)View.FindName("Caption");
        AppIcon = System.Drawing.Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location);
        if (AppIcon != null) {
            var logo = System.Windows.Interop.Imaging.CreateBitmapSourceFromHIcon(
                AppIcon.Handle, Int32Rect.Empty, BitmapSizeOptions.FromEmptyOptions());
            logo.Freeze();
            ((Image)View.FindName("CaptionLogo")).Source = logo;
        }
        NavStatus=Button("NavStatus"); NavOcr=Button("NavOcr"); OcrAction=Button("OcrAction");
        NavCardLayouts=Button("NavCardLayouts");
        NavChoiceLight=Button("NavChoiceLight");
        NavGameBadge=Button("NavGameBadge");
        RecommendationSound=(CheckBox)View.FindName("RecommendationSound");
        gameBadgeView=(StackPanel)View.FindName("GameBadgeView");
        PortraitOnCards=(CheckBox)View.FindName("PortraitOnCards");
        HoverBlueEdge=(CheckBox)View.FindName("HoverBlueEdge");
        DraftRankFrame=(CheckBox)View.FindName("DraftRankFrame");
        DraftRankFrameWidth=(Slider)View.FindName("DraftRankFrameWidth");
        choiceLightView=(StackPanel)View.FindName("ChoiceLightView");
        choiceLightStatus=(TextBlock)View.FindName("ChoiceLightStatus");
        NavPerformance=Button("NavPerformance");
        PerfContinue=(CheckBox)View.FindName("PerfContinue");
        performanceView=(StackPanel)View.FindName("PerformanceView");
        perfRows=(StackPanel)View.FindName("PerfRows");
        perfReading=(StackPanel)View.FindName("PerfReading");
        perfDetails=(StackPanel)View.FindName("PerfDetails");
        perfCpu=(TextBlock)View.FindName("PerfCpu");
        perfRam=(TextBlock)View.FindName("PerfRam");
        perfSummary=(TextBlock)View.FindName("PerfSummary");
        NavPerformance.Click+=delegate { ShowPage("performance"); };
        NavAutoLaunch=Button("NavAutoLaunch");
        AutoLaunchToggle=(CheckBox)View.FindName("AutoLaunchToggle"); AutoLaunchDetect=Button("AutoLaunchDetect");
        AutoExitToggle=(CheckBox)View.FindName("AutoExitToggle");
        autoLaunchView=(StackPanel)View.FindName("AutoLaunchView");
        autoLaunchDetail=(TextBlock)View.FindName("AutoLaunchDetail");
        autoLaunchBinding=(TextBlock)View.FindName("AutoLaunchBinding");
        ordinaryContent=(ScrollViewer)View.FindName("ContentScroll");
        // Keep the centre of this settings column fixed when a longer history needs the scrollbar.
        var perfOffset=new TranslateTransform();
        performanceView.RenderTransform=perfOffset;
        ordinaryContent.ScrollChanged+=delegate {
            perfOffset.X=ordinaryContent.ComputedVerticalScrollBarVisibility==Visibility.Visible
                ? Math.Max(0,ordinaryContent.ActualWidth-ordinaryContent.ViewportWidth)/2 : 0;
        };
        cardLayoutsView=(FrameworkElement)View.FindName("CardLayoutsView");
        CardLayouts=new CardLayoutsPage(View);
        Pause=(CheckBox)View.FindName("Pause");
        ocrValue=(TextBlock)View.FindName("OcrValue"); ocrState=(TextBlock)View.FindName("OcrState");
        signal1=(Ellipse)View.FindName("Signal1"); signal2=(Ellipse)View.FindName("Signal2");
        statusView=(StackPanel)View.FindName("StatusView"); ocrView=(StackPanel)View.FindName("OcrView");
        NavStatus.Click+=delegate { ShowPage("status"); };
        NavOcr.Click+=delegate { ShowPage("ocr"); };
        NavCardLayouts.Click+=delegate { ShowPage("card-layouts"); };
        NavAutoLaunch.Click+=delegate { ShowPage("autolaunch"); };
        AutoLaunchStatus(true, "正在定位 LeagueClient.exe…", false, "正在核验");
        InitialisePages();
        Button("NavData").Click += delegate { RefreshSyncHistory(); };
        ShowPage("status");
    }
    SkinText Text(string name) { return new SkinText((TextBlock)View.FindName(name)); }
    internal static FontFamily UiFamily() {
        string folder=Path.Combine(Program.Bundle,@"resources\desktop");
        if(!File.Exists(Path.Combine(folder,"DesktopUI-Regular.ttf")))throw new IOException("界面字体缺失，请重新获取完整程序。");
        return new FontFamily(new Uri(folder+Path.DirectorySeparatorChar),"./#Hextech Desktop UI");
    }
    Button Button(string name) { return (Button)View.FindName(name); }
    void UpdateMessage(string text) {
        dismissResult.Stop();
        Text("AppUpdateResult").Text = text;
        if (text.Length != 0 && CheckAppUpdate.IsEnabled) dismissResult.Start();
    }
    internal void BeginVersionCheck() {
        CheckAppUpdate.IsEnabled = false;
        UpdateMessage("正在检查版本…");
    }
    internal void ShowVersionResult(AssistantUpdate.Result result, bool manual, bool stagedReady = false) {
        CheckAppUpdate.IsEnabled = true;
        var link = OpenReleaseAction;
        bool hasRelease = result != null && result.Available != null;
        link.Visibility = hasRelease ? Visibility.Visible : Visibility.Collapsed;
        if (hasRelease)
            link.Content = stagedReady ? ("重启并更新 " + result.Available) : ("更新至 " + result.Available);
        if (manual && result != null) UpdateMessage(hasRelease ? "" : result.Message);
    }
    internal void RefreshIdleSubtitle() {
        var idle = Element("IdleSubtitle");
        if (idle == null) return;
        bool hasOther = Description.View.Visibility == Visibility.Visible
            || Element("ConfirmedHero").Visibility == Visibility.Visible
            || Element("RankedRuntimeDetail").Visibility == Visibility.Visible;
        idle.Visibility = (currentState == "ready" && !hasOther) ? Visibility.Visible : Visibility.Collapsed;
    }
    internal void Status(string state, bool ocrReady=false) {
        currentState = state;
        Button("StatusFix").Visibility=new[]{"missing","denied","download","error","failed","policy","restart","runtime-error","cancelled"}.Contains(state)?Visibility.Visible:Visibility.Collapsed;
        Primary.Visible = state=="paused" || Button("StatusFix").Visibility==Visibility.Visible;
        Primary.View.IsDefault = CurrentPage=="status" && Primary.Visible;
        Description.View.Visibility=Button("StatusFix").Visibility==Visibility.Visible || state=="installing" || state=="paused" ? Visibility.Visible : Visibility.Collapsed;
        string sigHex = state=="ready"?"#0AC8B9":state=="paused"?"#8F8A7F":"#C8AA6E";
        signal1.Fill=Brush(sigHex);
        var halo = View.FindName("Signal1Halo") as Ellipse;
        if (halo != null) halo.Fill = Brush("#2A" + sigHex.Substring(1));
        Pause.IsChecked=state=="paused";
        RefreshIdleSubtitle();

        // A supervisor failure does not invalidate a successful Windows OCR probe.
        signal2.Fill=Brush(ocrReady?"#0AC8B9":"#C8AA6E");
        OcrAction.Visibility=ocrReady?Visibility.Collapsed:Visibility.Visible;
        OcrAction.IsEnabled=!ocrReady&&state!="installing"&&state!="checking"&&state!="starting"&&state!="stopping"&&state!="recovering";
        OcrAction.IsDefault=CurrentPage=="ocr"&&OcrAction.IsEnabled;
        string status;
        if(ocrReady) status="已就绪";
        else switch(state) {
            case "checking": status="检测中"; break;
            case "installing": status="正在安装"; break;
            case "missing": status="未安装"; break;
            case "cancelled": status="安装已取消"; break;
            case "denied": status="安装权限不足"; break;
            case "download": status="下载未完成"; break;
            case "failed": status="安装未完成"; break;
            case "policy": status="安装受系统限制"; break;
            case "restart": status="需要重启系统"; break;
            case "error": case "probe-error": case "ocr-error": status="检测失败"; break;
            default: status="尚未确认"; break;
        }
        ((Ellipse)View.FindName("OcrDot")).Fill=signal2.Fill;
        ocrValue.Text=status;
        ocrState.Text="中文识别"+status;
        bool needsInstall=state=="missing"||state=="cancelled"||state=="denied"||state=="download"||state=="failed";
        OcrAction.Content=ocrReady?"":state=="installing"?"正在安装…":state=="checking"?"正在检测…":needsInstall?"安装 Windows 中文识别":"重新检测";
        OcrAction.BorderBrush=Brush(needsInstall?"#0AC8B9":"#C8AA6E");
        OcrAction.Background=Brush(needsInstall?"#0B191A":"#121419");
    }
    internal void CanPause(bool enabled) { Pause.IsEnabled=enabled; }
    internal void WindowModeStatus(int? mode) {
        string value = mode==2 ? "已开启" : mode==0 ? "未开启 · 全屏" : mode==1 ? "未开启 · 窗口" : "暂时无法确认";
        var label=Text("WindowModeValue");
        label.Text=value;
        label.View.Foreground=Brush(mode==2 ? "#4CD8C8" : mode==0 || mode==1 ? "#E2B96F" : "#9E988C");
        ((Ellipse)View.FindName("WindowModeDot")).Fill=Brush(mode==2 ? "#0AC8B9" : mode==0 || mode==1 ? "#E2B96F" : "#8F8A7F");
        Text("WindowModeAdvice").Text=mode==0 || mode==1
            ? "请切换到无边框模式，以便正常显示局内提示"
            : "暂未读到游戏设置，请在对局中确认是否已开启无边框模式";
        VisibleIf("WindowModeHint", mode!=2);
    }
    internal void AutoLaunchStatus(bool enabled, string detail, bool error=false, string binding=null) {
        AutoLaunchToggle.IsChecked=enabled;
        autoLaunchDetail.Text=String.IsNullOrWhiteSpace(detail)
            ? "未找到 LeagueClient.exe。打开联盟后点「重新检测」。"
            : detail;
        autoLaunchDetail.ToolTip=autoLaunchDetail.Text;
        autoLaunchDetail.Foreground=Brush(String.IsNullOrWhiteSpace(detail)?"#E49D8A":"#9E988C");
        autoLaunchBinding.Text=binding ?? (enabled?"已登记":"已关闭");
        bool checking=binding=="正在核验";
        bool confirmed=enabled && !error && !checking && !String.IsNullOrWhiteSpace(binding) && !String.IsNullOrWhiteSpace(detail);
        var summary=Text("LaunchValue");
        summary.Text=checking?"检测中":error?"待检查":!enabled?"已关闭":confirmed?"已启用":String.IsNullOrWhiteSpace(detail)?"待识别客户端":"待确认";
        summary.View.Foreground=Brush(confirmed?"#4CD8C8":!checking && !error && !enabled?"#9E988C":"#E2B96F");
        summary.View.ToolTip=autoLaunchBinding.Text;
        ((Ellipse)View.FindName("LaunchDot")).Fill=Brush(confirmed?"#0AC8B9":!checking && !error && !enabled?"#8F8A7F":"#E2B96F");
        autoLaunchBinding.Foreground=Brush(error?"#E49D8A":enabled?"#4CD8C8":"#9E988C");
    }
    internal void AutoExitStatus(bool enabled) {
        AutoExitToggle.IsChecked=enabled;
    }
    internal void ChoiceLightStatus(ShortcutSettings settings, bool error=false) {
        PortraitOnCards.IsChecked=settings.portraitOnCards;
        HoverBlueEdge.IsChecked=settings.hoverBlueEdge;
        DraftRankFrame.IsChecked=settings.draftRankFrame;
        DraftRankFrameWidth.Value=settings.draftRankFrameWidth;
        DraftRankFrameWidth.IsEnabled=settings.draftRankFrame;
        RecommendationSound.IsChecked=settings.recommendationSound;
        PopulatePreferences(settings,error);
    }
    internal void DataStatus(string version,string value,string detail,string cutoff=null) {
        var label=(TextBlock)View.FindName("DataVersion");
        var data=(TextBlock)View.FindName("DataValue");
        label.Text=String.IsNullOrWhiteSpace(version) ? "数据版本待确认"
            : version + (String.IsNullOrEmpty(cutoff) || cutoff=="待确认"
                ? "" : " · " + cutoff);
        label.ToolTip=String.IsNullOrEmpty(detail)?"在「启动与诊断」中查看数据更新":detail;
        Text("DataPatch").Text=String.IsNullOrWhiteSpace(version)?"数据版本待确认":version;
        bool ready = value=="已载入" || value=="已就绪";
        string shortVer = String.IsNullOrWhiteSpace(version) ? "" : version.Replace("国服 ", "").Trim();
        data.Text=ready && !String.IsNullOrWhiteSpace(shortVer) ? (shortVer + " 已就绪")
            : (String.IsNullOrWhiteSpace(value) ? "待确认" : value);
        data.Foreground=Brush(ready ? "#4CD8C8" : value=="读取失败" ? "#E49D8A" : "#E2B96F");
        data.ToolTip="在「启动与诊断」中查看数据更新";
        ((Ellipse)View.FindName("DataDot")).Fill=Brush(ready?"#0AC8B9":value=="读取失败"?"#E49D8A":"#E2B96F");
    }
    internal void DataOverview(string batch,string snapshot,string lastCheck,string result,string schedule,string warning) {
        Text("DataBatch").Text=batch;
        Text("DataSnapshot").Text=snapshot;
        Text("DataChecked").Text=lastCheck;
        Text("DataCheckResult").Text=result;
        Text("DataSchedule").Text=schedule;
        Text("DataWarning").Text=warning;
        VisibleIf("DataWarning",!String.IsNullOrWhiteSpace(warning));
        ((StackPanel)View.FindName("DataDetails")).Children.Clear();
        VisibleIf("DataInspector",false);
        RefreshSyncHistory();
    }
    [DataContract] sealed class SyncRecord {
        [DataMember] public string at, state, patch, reason;
        [DataMember] public int? seq;
    }
    [DataContract] sealed class SyncHistory {
        [DataMember] public SyncRecord[] rows;
    }
    static string SyncResult(SyncRecord row) {
        switch (row.state) {
            case "current": return "无数据更新";
            case "updated": return "已更新";
            case "pending-idle": return "已下载，空闲时启用";
            case "deferred-game": return "对局中，延后检查";
            case "error":
            case "kept-previous":
                switch (row.reason) {
                    case "检查超时": return "检查失败 · 连接超时";
                    case "安全连接失败": return "检查失败 · 安全连接异常";
                    case "请求受限": return "检查失败 · 请求受限";
                    case "网络连接失败": return "检查失败 · 网络异常";
                    case "数据校验失败": return "更新失败 · 数据校验异常";
                    case "数据格式不兼容": return "更新失败 · 数据格式不兼容";
                    case "更新源版本较旧": return "更新失败 · 更新源版本较旧";
                    default: return "检查失败";
                }
            default: return "结果待确认";
        }
    }
    void RefreshSyncHistory() {
        string folder=Path.Combine(Program.Profile,"data-updates-v2");
        var rows=(StackPanel)View.FindName("HistoryRows");
        rows.Children.Clear();
        SyncRecord[] records=null;
        try {
            var file=new FileInfo(Path.Combine(folder,"history.json"));
            if(file.Exists && file.Length<=262144) records=Program.ReadJson<SyncHistory>(file.FullName).rows;
        } catch(Exception) { /* Older installations have only the last status. */ }
        if(records==null || records.Length==0) {
            try {
                var last=Program.ReadJson<DataUpdateStatus>(Path.Combine(folder,"status.json"));
                records=new[]{new SyncRecord { at=last.checkedAt,state=last.state,
                    patch=last.installed==null?null:last.installed.patch,
                    seq=last.sourceSeq ?? (last.installed==null?null:last.installed.sourceSeq) }};
            } catch(Exception) { records=new SyncRecord[0]; }
        }
        var style=(Style)rows.FindResource("SettingsCopy");
        var culture=System.Globalization.CultureInfo.InvariantCulture;
        foreach(var row in records.Take(100)) {
            DateTimeOffset stamp;
            if(row==null || !DateTimeOffset.TryParse(row.at,culture,System.Globalization.DateTimeStyles.None,out stamp))continue;
            var line=new Grid { MinHeight=29 };
            foreach(int width in new[]{192,210,92})line.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(width) });
            line.ColumnDefinitions.Add(new ColumnDefinition());
            string patch=System.Text.RegularExpressions.Regex.IsMatch(row.patch??"",@"^[0-9]{1,4}\.[0-9]{1,4}$")?row.patch:"—";
            string[] values={stamp.ToOffset(TimeSpan.FromHours(8)).ToString("yyyy-MM-dd HH:mm:ss",culture),
                SyncResult(row),patch,row.seq>0?"第 "+row.seq+" 期":"—"};
            string color=row.state=="updated"?"#0AC8B9":row.state=="current"?"#F0E6D2":
                row.state=="error"||row.state=="kept-previous"?"#E4AE9B":"#C8AA6E";
            for(int i=0;i<values.Length;i++) {
                var cell=new TextBlock { Style=style,Text=values[i],Foreground=Brush(i==1?color:"#D3C7AD"),
                    VerticalAlignment=VerticalAlignment.Center };
                Grid.SetColumn(cell,i);
                line.Children.Add(cell);
            }
            rows.Children.Add(line);
        }
        if(rows.Children.Count==0)rows.Children.Add(new TextBlock {Style=style,Text="暂无同步记录，空闲时会自动检查。"});
        ((ScrollViewer)View.FindName("HistoryScroll")).ScrollToTop();
    }
    internal void DataDetail(string title,string value) {
        if(String.IsNullOrWhiteSpace(value))return;
        var rows=(StackPanel)View.FindName("DataDetails");
        var line=new Grid { Margin=new Thickness(0,5,0,0) };
        line.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(88) });
        line.ColumnDefinitions.Add(new ColumnDefinition());
        var style=(Style)rows.FindResource("SettingsCopy");
        line.Children.Add(new TextBlock { Style=style, Text=title });
        var description=new TextBlock { Style=style, Text=value, Foreground=Brush("#F0E6D2") };
        Grid.SetColumn(description,1);
        line.Children.Add(description);
        rows.Children.Add(line);
        VisibleIf("DataInspector",true);
    }
    static string Metric(double? value, string format, string unit) {
        return value.HasValue ? value.Value.ToString(format, System.Globalization.CultureInfo.InvariantCulture) + unit : "—";
    }
    [StructLayout(LayoutKind.Sequential)]
    struct MemoryStatus {
        public uint length, load;
        public ulong totalPhysical, availablePhysical, totalPageFile, availablePageFile,
            totalVirtual, availableVirtual, availableExtendedVirtual;
    }
    [DllImport("kernel32.dll")]
    static extern bool GlobalMemoryStatusEx(ref MemoryStatus status);
    static double TotalPhysicalMiB() {
        var status=new MemoryStatus { length=(uint)Marshal.SizeOf(typeof(MemoryStatus)) };
        return GlobalMemoryStatusEx(ref status) ? status.totalPhysical / (1024.0*1024.0) : 0;
    }
    static string MemoryShare(double? amount, double total) {
        if(!amount.HasValue || total<=0) return "—";
        double percent=amount.Value*100/total;
        return percent>0 && percent<0.01 ? "<0.01%" : Metric(percent,"0.##","%");
    }
    TextBlock PerfText(string text, bool value) {
        // Resolve through the settings pane so type, weight and baselines follow the other pages.
        return new TextBlock {
            Text=text, Style=(Style)perfRows.FindResource(value ? "SettingsValue" : "SettingsCopy"),
            VerticalAlignment=VerticalAlignment.Center
        };
    }
    void PerfTableRow(StackPanel target, string[] cells, bool header, string[] hints=null) {
        var grid=new Grid { Margin=new Thickness(0, header ? 8 : 2, 0, 0) };
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(1.35,GridUnitType.Star) });
        for(int i=1;i<cells.Length;i++) grid.ColumnDefinitions.Add(new ColumnDefinition());
        for(int i=0;i<cells.Length;i++) {
            var text=PerfText(cells[i],!header && i>0);
            if(hints!=null && hints[i]!=null) text.ToolTip=hints[i];
            if(!header && i==0) text.Foreground=Brush("#F0E6D2");
            if(i>0) text.TextAlignment=TextAlignment.Right;
            text.Margin=new Thickness(i>0 ? 5 : 0,0,0,0);
            Grid.SetColumn(text,i);
            grid.Children.Add(text);
        }
        target.Children.Add(grid);
    }
    static string GamePhase(string raw) {
        return raw=="联盟客户端" ? "客户端开启" : String.IsNullOrWhiteSpace(raw) ? "阶段未知" : raw;
    }
    static readonly string[] perfPhaseOrder={"联盟未运行","客户端开启","选人","加载","对局","选卡","阵亡"};
    static int PhaseOrder(PerfPhase phase) {
        int order=Array.IndexOf(perfPhaseOrder,GamePhase(phase.phase));
        return order<0 ? perfPhaseOrder.Length : order;
    }
    static string SampleClock(string stamp) {
        DateTimeOffset time;
        return DateTimeOffset.TryParse(stamp, out time) ? time.ToLocalTime().ToString("HH:mm:ss") : "—";
    }
    static string WindowCaption(PerformanceReport report) {
        DateTimeOffset end;
        if(!DateTimeOffset.TryParse(report.sampledAt,out end)) return "游戏阶段  " + GamePhase(report.phase);
        end=end.ToLocalTime();
        int window=report.windowSeconds;
        if(window<=0) return "游戏阶段  " + GamePhase(report.phase) + "     采样于  " + end.ToString("HH:mm:ss");
        var start=end.AddSeconds(-window);
        var format=start.Date==end.Date ? "HH:mm:ss" : "MM-dd HH:mm:ss";
        string length=window%60==0 ? (window/60)+" 分钟" : window+" 秒";
        return "游戏阶段  " + GamePhase(report.phase) + "     最近 " + length + "   " + start.ToString(format) + " – " + end.ToString(format);
    }
    static string Duration(double? seconds) {
        return seconds.HasValue ? (seconds.Value<60 ? seconds.Value.ToString("0.#")+" 秒" : (seconds.Value/60).ToString("0.#")+" 分钟") : "—";
    }
    void PerfValuesRow(string name,PerfDistribution stats,string format,string unit) {
        stats=stats ?? new PerfDistribution();
        PerfTableRow(perfDetails,new[]{name, Metric(stats.mean,format,unit),
            Metric(stats.p95,format,unit),Metric(stats.peak,format,unit),
            Duration(stats.coverageSeconds)},false);
    }
    void PerfTotals(TextBlock current, double? reading, PerfDistribution stats, string format, string unit) {
        stats=stats ?? new PerfDistribution();
        current.Text=Metric(reading,format,unit);
        Text(current.Name+"Mean").Text=Metric(stats.mean,format,unit);
        Text(current.Name+"Peak").Text=Metric(stats.peak,format,unit);
        Text(current.Name+"Time").Text=SampleClock(stats.peakAt);
    }
    void PerfPhaseRow(PerfPhase phase, bool shared) {
        var ram=(shared ? phase.stats.workingSetMiB : phase.stats.privateWorkingSetMiB) ?? new PerfDistribution();
        var cpu=phase.stats.cpuPct ?? new PerfDistribution();
        PerfTableRow(perfRows,new[]{GamePhase(phase.phase),
                Metric(ram.mean,"0.#"," MB"), Metric(ram.peak,"0.#"," MB"),
                Metric(cpu.mean,"0.###","%"), Metric(cpu.peak,"0.###","%")},false,
            new[]{null,null,"峰值时间  "+SampleClock(ram.peakAt),null,"峰值时间  "+SampleClock(cpu.peakAt)});
    }
    void PerfNote(string text) {
        var note=PerfText(text,false);
        note.Margin=new Thickness(0,5,0,0);
        perfDetails.Children.Add(note);
    }
    internal void ShowPerformance(PerformanceReport report, string message) {
        perfRows.Children.Clear();
        perfDetails.Children.Clear();
        perfReading.Visibility=report==null ? Visibility.Collapsed : Visibility.Visible;
        if(report==null) { perfSummary.Text=message; return; }
        perfSummary.Text=WindowCaption(report);
        var current=report.current ?? new PerfValues();
        var stats=report.stats ?? new PerfMetrics();
        // Keep the same measure for the whole table, including the historical
        // rows. PrivateUsage (commit) must never stand in for resident memory.
        bool shared=!current.privateWorkingSetMiB.HasValue && current.workingSetMiB.HasValue
            && (stats.privateWorkingSetMiB==null || !stats.privateWorkingSetMiB.peak.HasValue);
        var ram=(shared ? stats.workingSetMiB : stats.privateWorkingSetMiB) ?? new PerfDistribution();
        var currentRam=shared ? current.workingSetMiB : current.privateWorkingSetMiB;
        double total=TotalPhysicalMiB();
        string label=shared?"内存（含共享）":"内存";
        Text("PerfRamLabel").Text=label;
        PerfTotals(perfRam,currentRam,ram,"0.#"," MB");
        Text("PerfRamShare").Text=MemoryShare(currentRam,total);
        Text("PerfRamShareMean").Text=MemoryShare(ram.mean,total);
        Text("PerfRamSharePeak").Text=MemoryShare(ram.peak,total);
        PerfTotals(perfCpu,current.cpuPct,stats.cpuPct,"0.###","%");
        string capacity=total>0 ? "本机总内存 "+Metric(total/1024,"0.#"," GB。") : "未读到总内存，无法计算占比。";
        int processors=report.logicalProcessors>0 ? report.logicalProcessors : Environment.ProcessorCount;
        Text("PerfScope").Text=capacity+(shared
            ? "占用含共享内存，多个组件可能重复计算。"
            : "助手独占的内存可对照任务管理器的「专用工作集」。")
            +"\nCPU 按整机 100% 计算。本机有 "+processors+" 个逻辑处理器，单个满载约占 "+Metric(100.0/processors,"0.##","%。");
        if(ram.peak.HasValue && !ram.mean.HasValue)
            perfSummary.Text+="    等待下一次采样计算平均值";
        PerfNote("不含游戏。CPU 按整机算。进程分组和刷新时间不同，读数可能与任务管理器略有差异。");
        PerfNote("旧版「私有内存」指系统为助手分配的总量（私有提交量），其中部分数据可能已移到磁盘。");
        PerfTableRow(perfDetails,new[]{"助手指标","平均","P95","峰值","有效时长"},true);
        PerfValuesRow(label,ram,"0.#"," MB");
        PerfValuesRow("私有提交量",stats.privateMiB,"0.#"," MB");
        PerfValuesRow("CPU（整机）",stats.cpuPct,"0.###","%");
        PerfNote((report.intervalSeconds>0 ? "每 "+report.intervalSeconds+" 秒采样一次。" : "")+
            "平均按有效时长算，峰值取最高读数。95% 的有效时长内，占用不超过 P95。");
        if(report.phaseStats!=null && report.phaseStats.Length>0) {
            var heading=PerfText("各阶段占用",true);
            heading.Margin=new Thickness(0,10,0,0);
            perfRows.Children.Add(heading);
            PerfTableRow(perfRows,new[]{"游戏阶段","内存平均","内存峰值","CPU 平均","CPU 峰值"},true);
            foreach(var phase in report.phaseStats.Where(p=>p!=null && p.stats!=null).OrderBy(PhaseOrder)) {
                PerfPhaseRow(phase,shared);
            }
        }
        var observer=report.monitor ?? new PerfValues();
        PerfNote("监测工具另计    "+label+"  "+
            Metric(shared?observer.workingSetMiB:observer.privateWorkingSetMiB,"0.#"," MB")
            +"     CPU  "+Metric(observer.cpuPct,"0.###","%"));
    }
    static SolidColorBrush Brush(string color) { return new SolidColorBrush((Color)ColorConverter.ConvertFromString(color)); }
}

[DataContract] internal sealed class PerfValues {
    [DataMember] public double? cpuPct, privateMiB, workingSetMiB, privateWorkingSetMiB;
}
[DataContract] internal sealed class PerfDistribution {
    [DataMember] public double? mean,p95,peak,coverageSeconds;
    [DataMember] public string peakAt;
}
[DataContract] internal sealed class PerfMetrics {
    [DataMember] public PerfDistribution cpuPct, privateMiB, workingSetMiB, privateWorkingSetMiB;
}
[DataContract] internal sealed class PerfPhase {
    [DataMember] public string phase;
    [DataMember] public PerfMetrics stats;
}
[DataContract] internal sealed class PerformanceReport {
    [DataMember] public string phase,sampledAt;
    [DataMember] public double wall,coverageSeconds;
    [DataMember] public bool running;
    [DataMember] public int monitorPid,intervalSeconds,windowSeconds,logicalProcessors;
    [DataMember] public PerfValues current, monitor;
    [DataMember] public PerfMetrics stats;
    [DataMember] public PerfPhase[] phaseStats;
}

[DataContract] internal sealed class CardPreviewIndex {
    [DataMember] public int cardWidth, cardHeight;
    [DataMember] public CardPreviewSample[] samples;
}
[DataContract] internal sealed class CardPreviewSample {
    [DataMember] public string id { get; set; }
    [DataMember] public string name { get; set; }
    [DataMember] public int height;
    [DataMember] public CardPreviewPlacement[] positions;
}
[DataContract] internal sealed class CardPreviewPlacement {
    [DataMember] public string id;
    [DataMember] public int top;
}

internal sealed class CardLayoutTile : INotifyPropertyChanged {
    public string Id { get; private set; }
    public string Name { get; private set; }
    public string Mark { get; private set; }
    public DrawingImage Thumbnail { get; private set; }
    internal readonly DrawingImage Card;
    public event PropertyChangedEventHandler PropertyChanged;

    internal CardLayoutTile(CardLayoutOption option, DrawingImage card, DrawingImage thumbnail) {
        Id=option.id; Name=option.id=="original"?"经典":option.name; Card=card; Thumbnail=thumbnail;
    }
    internal void MarkCurrent(string key) {
        Mark=key==Id?"当前":"";
        var notify=PropertyChanged;
        if(notify!=null)notify(this,new PropertyChangedEventArgs("Mark"));
    }
}

internal sealed class CardLayoutsPage {
    const int GalleryColumns=2;
    internal readonly ListBox Samples, Gallery;
    internal readonly Button Save;
    readonly Image savedCard, draftCard;
    readonly TextBlock savedName, draftName, feedback, sampleMode, layoutCount;
    readonly string folder=Path.Combine(Program.Bundle,@"mvp\data\card-style-preview");
    CardPreviewIndex index;
    CardLayoutOption[] layouts;
    CardLayoutTile[] tiles;
    string saved;

    internal CardLayoutsPage(FrameworkElement view) {
        Samples=(ListBox)view.FindName("CardSampleSelect"); Gallery=(ListBox)view.FindName("CardLayoutSelect");
        Save=(Button)view.FindName("CardLayoutSave");
        savedCard=(Image)view.FindName("SavedCardPreview"); draftCard=(Image)view.FindName("DraftCardPreview");
        savedName=(TextBlock)view.FindName("SavedLayoutName"); draftName=(TextBlock)view.FindName("DraftLayoutName");
        feedback=(TextBlock)view.FindName("CardLayoutFeedback");
        sampleMode=(TextBlock)view.FindName("CardSampleMode");
        layoutCount=(TextBlock)view.FindName("CardLayoutCount");
        Samples.SelectionChanged+=delegate {
            var sample=Samples.SelectedItem as CardPreviewSample;
            if(sample!=null)LoadSample(sample);
        };
        Gallery.SelectionChanged+=delegate { Compare(); };
        Gallery.PreviewKeyDown+=OnGalleryKeyDown;
    }
    internal string SavedName {
        get { var opt=layouts==null?null:Array.Find(layouts,v=>v.id==saved); return opt==null?"":opt.id=="original"?"经典":opt.name; }
    }
    internal ImageSource SampleArt() {
        if(index==null || index.samples.Length==0)return null;
        var s=index.samples[0];
        var pos=Array.Find(s.positions,v=>v.id==saved);
        return pos==null?null:Compose(Load(s.id+".png"),Load(s.id+"-"+saved+".png"),pos.top,0);
    }
    internal string SelectedKey { get { return Gallery.SelectedValue as string; } }
    internal void Configure(CardLayoutIndex presets, string selected) {
        index=Program.ReadJson<CardPreviewIndex>(Path.Combine(folder,"index.json"));
        layouts=presets.layouts; saved=selected;
        layoutCount.Text = layouts.Length + " 套";
        Samples.ItemsSource=index.samples;
    }
    internal void Open() {
        if(Samples.SelectedIndex<0)Samples.SelectedIndex=0;
        FocusSelection();
    }
    void OnGalleryKeyDown(object sender, KeyEventArgs args) {
        if(Keyboard.Modifiers!=ModifierKeys.None || Gallery.Items.Count==0) return;
        int index=Math.Max(0,Gallery.SelectedIndex);
        int next=index;
        switch(args.Key) {
            case Key.Left: if(index%GalleryColumns>0)next--; break;
            case Key.Right: if(index%GalleryColumns<GalleryColumns-1)next++; break;
            case Key.Up: next-=GalleryColumns; break;
            case Key.Down: next+=GalleryColumns; break;
            default: return;
        }
        args.Handled=true;
        if(next<0 || next>=Gallery.Items.Count || next==Gallery.SelectedIndex) return;
        Gallery.SelectedIndex=next;
        FocusSelection();
    }
    void FocusSelection() {
        var selected=Gallery.SelectedItem;
        if(selected==null) return;
        Gallery.ScrollIntoView(selected);
        var item=Gallery.ItemContainerGenerator.ContainerFromItem(selected) as UIElement;
        (item??Gallery).Focus();
    }
    void LoadSample(CardPreviewSample sample) {
        try {
            var background=Load(sample.id+".png");
            var draft=SelectedKey??saved;
            var choices=new CardLayoutTile[layouts.Length];
            for(int i=0;i<layouts.Length;i++) {
                var option=layouts[i];
                var placement=Array.Find(sample.positions, pos=>pos.id==option.id);
                var art=Load(sample.id+"-"+option.id+".png");
                int thumbnailHeight=sample.height==90?188:266;
                choices[i]=new CardLayoutTile(option,Compose(background,art,placement.top,0),
                                               Compose(background,art,placement.top,index.cardHeight-thumbnailHeight));
                choices[i].MarkCurrent(saved);
            }
            sampleMode.Text=sample.height==90?"紧凑版 · 90 px":"正常版 · 180 px";
            tiles=choices; Gallery.ItemsSource=choices; Gallery.SelectedValue=draft;
            Gallery.ScrollIntoView(Gallery.SelectedItem);
        } catch(Exception error) {
            Program.Log("card preview: "+error.Message);
            Save.IsEnabled=false;
            Message("示例加载失败。",true);
        }
    }
    BitmapImage Load(string file) {
        var bitmap=new BitmapImage();
        bitmap.BeginInit(); bitmap.CacheOption=BitmapCacheOption.OnLoad;
        bitmap.UriSource=new Uri(Path.Combine(folder,file)); bitmap.EndInit(); bitmap.Freeze();
        return bitmap;
    }
    DrawingImage Compose(BitmapSource background,BitmapSource art,int top,int crop) {
        var drawings=new DrawingGroup();
        drawings.Children.Add(new ImageDrawing(background,new Rect(0,-crop,index.cardWidth,index.cardHeight)));
        drawings.Children.Add(new ImageDrawing(art,new Rect(0,top-crop,index.cardWidth,art.PixelHeight)));
        if(crop>0)drawings.ClipGeometry=new RectangleGeometry(new Rect(0,0,index.cardWidth,index.cardHeight-crop));
        var result=new DrawingImage(drawings);
        result.Freeze(); return result;
    }
    void Compare() {
        var draft=Gallery.SelectedItem as CardLayoutTile;
        if(tiles==null || draft==null) return;
        var current=Array.Find(tiles,tile=>tile.Id==saved);
        savedName.Text=current.Name; savedCard.Source=current.Card;
        draftName.Text=draft.Name; draftCard.Source=draft.Card;
        Save.IsEnabled=draft.Id!=saved;
        feedback.Text=Save.IsEnabled?"保存后应用到选卡":"正在使用此版式";
        feedback.Foreground=new SolidColorBrush(Color.FromRgb(181,176,162));
    }
    internal void MarkSaved(string key) {
        saved=key;
        foreach(var tile in tiles)tile.MarkCurrent(key);
        Compare(); Message("已保存 · 下次选卡生效",false);
        FocusSelection();
    }
    internal void Message(string text,bool error) {
        feedback.Text=text;
        feedback.Foreground=new SolidColorBrush(error?Color.FromRgb(228,174,155):Color.FromRgb(164,214,178));
    }
}
