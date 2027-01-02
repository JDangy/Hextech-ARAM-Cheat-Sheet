using System;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;

internal sealed partial class LeagueSkin {
    internal Button NavLibrary, NavDatabase, NavSettings, NavRanked, NavRankedSettings, NavRankedLedger, NavRankedPreview, NavCardLayoutsTab, ButtonForData;
    internal Button QuickRankedSettings, QuickRankedPreview, QuickAramDatabase, QuickAramSettings;
    internal Button RankedClearLedger, RankedSyncNow, RankedLedgerRefresh, CleanOldCacheButton;
    internal Button UpdaterSaveConfigButton, UpdaterClearTokenButton, UpdaterCheckButton, UpdaterDownloadButton, UpdaterRestartButton;
    internal TextBox UpdaterRepoBox;
    internal PasswordBox UpdaterTokenBox;
    internal Button PreviewRankedBp, PreviewRankedLoading, PreviewRankedIngame, PreviewRankedStop;
    internal Button RestartAsAdmin, RankedRestartAsAdmin;
    internal Action<Action<ShortcutSettings>> ChangePreference;
    RuneLibrary library;
    MediaPlayer audition;
    string[] sections={"draft","choice-light","game-badge"};
    string[] sectionViews={"DraftGroup","ChoiceGroup","GameGroup"};
    Button[] sectionLinks;
    FrameworkElement Element(string name) { return (FrameworkElement)View.FindName(name); }
    CheckBox Check(string name) { return (CheckBox)Element(name); }
    Slider Volume { get { return (Slider)Element("RecommendationVolume"); } }
    void SelectTag(Button b,bool yes) { b.Tag=yes?"selected":""; }
    void VisibleIf(string name,bool yes) { Element(name).Visibility=yes?Visibility.Visible:Visibility.Collapsed; }
    internal void SetHero(string hero) {
        Text("ConfirmedHero").Text=String.IsNullOrWhiteSpace(hero)?"":"当前英雄   "+hero;
        VisibleIf("ConfirmedHero",!String.IsNullOrWhiteSpace(hero));
        RefreshIdleSubtitle();
    }
    internal void SetRankedRuntimeDetail(string detail) {
        Text("RankedRuntimeDetail").Text=detail??"";
        VisibleIf("RankedRuntimeDetail",!String.IsNullOrWhiteSpace(detail));
        RefreshIdleSubtitle();
    }
    internal void SetRuntimePrivilege(bool isAdmin) {
        var label = Text("RuntimePrivilegeValue");
        label.Text = isAdmin ? "管理员（兼容 WeGame 提权客户端）" : "标准权限";
        label.View.Foreground = Brush(isAdmin ? "#4CD8C8" : "#9E988C");
        if (isAdmin) SetWeGameElevationHint(false);
    }
    internal void SetWeGameElevationHint(bool visible) {
        VisibleIf("WeGameElevationBanner", visible);
        VisibleIf("RankedElevationBanner", visible);
        if (!visible) SetWeGameElevationFeedback(null, false);
    }
    internal void SetWeGameElevationFeedback(string text, bool isError) {
        string color = isError ? "#E49D8A" : "#C8AA6E";
        bool show = !String.IsNullOrWhiteSpace(text);
        foreach (string name in new[] { "WeGameElevationFeedback", "RankedElevationFeedback" }) {
            var label = Text(name);
            label.Text = text ?? "";
            label.View.Foreground = Brush(color);
            VisibleIf(name, show);
        }
    }
    internal void SetElevatedRestartBusy(bool busy) {
        RestartAsAdmin.IsEnabled = !busy;
        RankedRestartAsAdmin.IsEnabled = !busy;
    }
    bool recordingBookKey;
    int currentBookKey=ShortcutSettings.DefaultBookKey;
    static string BookKeyLabel(int key) {
        if(key>=0x70 && key<=0x7B) return "F"+(key-0x6F);
        if(key>=0xBA && key<=0xC0) return ";=,-./~"[key-0xBA].ToString();
        if(key>=0xDB && key<=0xDE) return "[\\]'"[key-0xDB].ToString();
        return key==0xE2 ? "OEM 102" : ((char)key).ToString();
    }
    void DrawBookKey() {
        Button("BookKeyButton").Content=recordingBookKey?"请按键":BookKeyLabel(currentBookKey);
        Button("ResetBookKey").IsEnabled=currentBookKey!=ShortcutSettings.DefaultBookKey;
        Text("BookKeyHint").Text=recordingBookKey?"按一个字母、数字、标点或 F1–F12，按 Esc 取消。":
            currentBookKey==ShortcutSettings.DefaultBookKey?"松开按键收起，点击右侧圆标可固定手册。":
            "游戏也会收到这个按键，请避开已绑定的操作。点击右侧圆标可固定手册。";
    }
    void BindBookKey() {
        var button=Button("BookKeyButton");
        Action cancel=delegate {recordingBookKey=false; DrawBookKey();};
        button.Click+=delegate {
            recordingBookKey=!recordingBookKey && button.Focus();
            DrawBookKey();
        };
        button.LostKeyboardFocus+=delegate {if(recordingBookKey) cancel();};
        button.IsVisibleChanged+=delegate {if(recordingBookKey && !button.IsVisible) cancel();};
        button.PreviewKeyDown+=(sender,e)=>{
            if(!recordingBookKey) return;
            if(e.KeyboardDevice.Modifiers!=System.Windows.Input.ModifierKeys.None) {cancel();return;}
            e.Handled=true;
            if(e.IsRepeat) return;
            var key=e.Key==System.Windows.Input.Key.ImeProcessed ? e.ImeProcessedKey : e.Key;
            if(key==System.Windows.Input.Key.Escape) {cancel();return;}
            int vk=System.Windows.Input.KeyInterop.VirtualKeyFromKey(key);
            if(!ShortcutSettings.AllowedBookKey(vk)) {
                Text("BookKeyHint").Text="这个键不可用，请改按字母、数字、标点或 F1–F12。Esc 取消。";
                return;
            }
            cancel();
            if(vk!=currentBookKey) Change(s=>s.bookKey=vk);
        };
        Button("ResetBookKey").Click+=delegate {cancel();Change(s=>s.bookKey=ShortcutSettings.DefaultBookKey);};
    }
    void InitialisePages() {
        BindBookKey();
        NavSettings=Button("NavSettings"); NavDatabase=NavLibrary=Button("NavDatabase"); ButtonForData=Button("NavData");
        NavRanked=NavRankedSettings=Button("NavRanked"); NavRankedLedger=Button("NavRankedLedger"); NavRankedPreview=Button("NavRankedPreview");
        NavCardLayoutsTab=Button("NavCardLayoutsTab");
        QuickRankedSettings=Button("QuickRankedSettings"); QuickRankedPreview=Button("QuickRankedPreview");
        QuickAramDatabase=Button("QuickAramDatabase"); QuickAramSettings=Button("QuickAramSettings");
        RankedClearLedger=Button("RankedClearLedger"); RankedSyncNow=Button("RankedSyncNow");
        RankedLedgerRefresh=Button("RankedLedgerRefresh"); CleanOldCacheButton=Button("CleanOldCacheButton");
        UpdaterSaveConfigButton=Button("UpdaterSaveConfigButton"); UpdaterClearTokenButton=Button("UpdaterClearTokenButton");
        UpdaterCheckButton=Button("UpdaterCheckButton"); UpdaterDownloadButton=Button("UpdaterDownloadButton");
        UpdaterRestartButton=Button("UpdaterRestartButton");
        UpdaterRepoBox=(TextBox)Element("UpdaterRepoBox");
        UpdaterTokenBox=(PasswordBox)Element("UpdaterTokenBox");
        UpdaterTokenBox.PasswordChanged+=delegate { UpdateUpdaterTokenHintVisibility(); };
        PreviewRankedBp=Button("PreviewRankedBp"); PreviewRankedLoading=Button("PreviewRankedLoading");
        PreviewRankedIngame=Button("PreviewRankedIngame"); PreviewRankedStop=Button("PreviewRankedStop");
        RestartAsAdmin=Button("RestartAsAdmin"); RankedRestartAsAdmin=Button("RankedRestartAsAdmin");
        sectionLinks=new[]{Button("NavDraft"),NavChoiceLight,NavGameBadge};
        NavSettings.Click+=delegate{ ShowPage("draft"); };
        NavRanked.Click+=delegate{ ShowPage("ranked-settings"); };
        NavRankedLedger.Click+=delegate{ ShowPage("ranked-ledger"); };
        NavRankedPreview.Click+=delegate{ ShowPage("ranked-preview"); };
        sectionLinks[0].Click+=delegate{ ShowPage("draft"); };
        NavChoiceLight.Click+=delegate{ ShowPage("choice-light"); };
        NavGameBadge.Click+=delegate{ ShowPage("game-badge"); };
        NavCardLayoutsTab.Click+=delegate{ Navigate(NavCardLayouts); };
        NavDatabase.Click+=delegate{ ShowPage("library"); };
        ButtonForData.Click+=delegate{ ShowPage("data"); };
        Button("NavDiagnostics").Click+=delegate{ Navigate(NavAutoLaunch); };
        Button("StatusFix").Click+=delegate{ Navigate(OcrAction.IsEnabled?NavOcr:NavAutoLaunch); };
        Button("BackToChoice").Click+=delegate{ Navigate(NavChoiceLight); };
        QuickRankedSettings.Click+=delegate{ Navigate(NavRanked); };
        QuickRankedPreview.Click+=delegate{ Navigate(NavRankedPreview); };
        QuickAramDatabase.Click+=delegate{ Navigate(NavDatabase); };
        QuickAramSettings.Click+=delegate{ Navigate(NavSettings); };
        PreviewToggle("ShowDraft","TeamExample","RoutesExample","LoadingExample");
        PreviewToggle("ShowChoice","CardExample");
        PreviewToggle("ShowGame","GameExample");
        BindSwitch("DraftRank",(s,v)=>s.draftRankEnabled=v);
        BindSwitch("DraftTeam",(s,v)=>s.team=v);
        BindSwitch("DraftRoutes",(s,v)=>s.routes=v);
        BindSwitch("LoadingStats",(s,v)=>s.loading=v);
        BindSwitch("RankedBpCounter",(s,v)=>s.rankedBpCounter=v);
        BindSwitch("RankedBpRunes",(s,v)=>s.rankedBpRunes=v);
        BindSwitch("RankedBpComp",(s,v)=>s.rankedBpComp=v);
        BindSwitch("RankedMatchupCard",(s,v)=>s.rankedMatchupCard=v);
        BindSwitch("RankedLedger",(s,v)=>s.rankedLedger=v);
        BindSwitch("RankedAutoUpdate",(s,v)=>s.rankedAutoUpdate=v);
        BindSwitch("RankedSpellStopwatch",(s,v)=>s.rankedSpellStopwatch=v);
        BindSwitch("RankedCustomPractice",(s,v)=>s.rankedCustomPractice=v);
        BindSwitch("RankedStats",(s,v)=>s.rankedStats=v);
        BindSwitch("RankedSgp",(s,v)=>s.rankedSgp=v);
        BindSwitch("RankedJunglerScout",(s,v)=>s.rankedJunglerScout=v);
        BindSwitch("TabStrip",(s,v)=>s.tab=v);
        BindSwitch("ShopPanel",(s,v)=>s.shop=v);
        Button("CounterSrcDual").Click+=delegate{ Change(s=>s.rankedCounterSource="dual"); };
        Button("CounterSrcQq101").Click+=delegate{ Change(s=>s.rankedCounterSource="qq101"); };
        Button("CounterSrcOpgg").Click+=delegate{ Change(s=>s.rankedCounterSource="opgg"); };
        Button("ResetDraft").Click+=delegate{ Change(s=>{s.draftRankEnabled=s.team=s.routes=s.loading=true;s.draftRankFrame=false;s.draftRankFrameWidth=2;}); };
        Button("ResetRanked").Click+=delegate{ Change(s=>{s.rankedStats=s.rankedSgp=s.rankedJunglerScout=s.rankedBpCounter=s.rankedBpRunes=s.rankedBpComp=s.rankedMatchupCard=s.rankedLedger=s.rankedAutoUpdate=true;s.rankedSpellStopwatch=false;s.rankedCustomPractice=false;s.rankedCounterSource="dual";}); };
        Button("ResetGame").Click+=delegate{ Change(s=>{s.tab=s.shop=true;s.bookKey=ShortcutSettings.DefaultBookKey;}); };
        Button("ResetChoice").Click+=delegate{ Change(s=>{s.effect="full";s.volume=100;s.recommendationSound=true;s.portraitOnCards=s.hoverBlueEdge=false;}); };
        Button("FxFull").Click+=delegate{ Change(s=>s.effect="full"); };
        Button("FxStatic").Click+=delegate{ Change(s=>s.effect="static"); };
        Button("FxOff").Click+=delegate{ Change(s=>s.effect="off"); };
        Volume.ValueChanged+=delegate{ Change(s=>s.volume=(int)Math.Round(Volume.Value)); };
        Button("PlaySound").Click+=delegate{
            try {
                if(audition==null) {
                    audition=new MediaPlayer();
                    audition.MediaFailed+=delegate{ Text("SettingFeedback").Text="试听失败，请检查播放设备"; };
                }
                audition.Open(new Uri(Path.Combine(Program.Bundle,@"resources\desktop\choice-fx\audio\acquire.wav")));
                audition.Volume=Volume.Value/100;
                audition.Play();
            } catch(Exception) {Text("SettingFeedback").Text="暂时无法试听";}
        };
    }
    void PreviewToggle(string name,params string[] previews) {
        var button=Button(name);
        button.Click+=delegate{
            bool show=Element(previews[0]).Visibility!=Visibility.Visible;
            foreach(string preview in previews)VisibleIf(preview,show);
            button.Content=show?"收起预览":"预览";
        };
    }
    internal void RefreshBook(){ if(CurrentPage=="library" && library!=null)library.Open(false); }
    void Change(Action<ShortcutSettings> apply) { if(ChangePreference!=null)ChangePreference(apply); }
    void BindSwitch(string name,Action<ShortcutSettings,bool> setter) {
        var box=Check(name);
        box.Click+=delegate{ Change(s=>setter(s,box.IsChecked==true)); };
    }
    void Navigate(Button b) { b.RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Button.ClickEvent)); }
    internal void ShowPage(string page) {
        int group=Array.IndexOf(sections,page);
        bool layout=page=="card-layouts", prefs=group>=0 || layout, home=page=="status", book=page=="library";
        bool rankedSettings=page=="ranked-settings", rankedLedger=page=="ranked-ledger", rankedPreview=page=="ranked-preview";
        bool ranked=rankedSettings || rankedLedger || rankedPreview;
        bool diag=!home && !prefs && !book && !ranked;
        CurrentPage=page;
        if(audition!=null)audition.Stop();
        SelectTag(NavStatus,home);SelectTag(NavSettings,prefs);SelectTag(NavDatabase,book);
        SelectTag(NavRanked,rankedSettings);SelectTag(NavRankedLedger,rankedLedger);SelectTag(NavRankedPreview,rankedPreview);
        SelectTag(Button("NavDiagnostics"),diag);
        Element("MainContent").VerticalAlignment=home?VerticalAlignment.Center:VerticalAlignment.Top;
        VisibleIf("SettingsBar",prefs); VisibleIf("DiagnosticsBar",diag);
        VisibleIf("PageBreadcrumb",!prefs && !diag);
        if(!prefs && !diag) {
            Text("PageBreadcrumb").Text=home?"概览  /  运行总览":
                rankedSettings?"排位模式  /  排位设置":
                rankedLedger?"排位模式  /  对线账本":
                rankedPreview?"排位模式  /  预览与数据":
                "海克斯大乱斗  /  英雄数据库";
        }
        VisibleIf("LibraryView",book);
        VisibleIf("DataView",page=="data");
        VisibleIf("ContentScroll",!layout && !book);
        VisibleIf("CardLayoutsView",layout);
        VisibleIf("StatusView",home);
        VisibleIf("ChoiceLightView",group>=0);
        VisibleIf("RankedSettingsView",rankedSettings);
        VisibleIf("RankedLedgerView",rankedLedger);
        VisibleIf("RankedPreviewView",rankedPreview);
        VisibleIf("AutoLaunchView",page=="autolaunch");
        VisibleIf("PerformanceView",page=="performance");
        VisibleIf("OcrView",page=="ocr");
        SelectTag(NavPerformance,page=="performance");
        SelectTag(NavOcr,page=="ocr"); SelectTag(NavAutoLaunch,page=="autolaunch"); SelectTag(ButtonForData,page=="data");
        SelectTag(NavCardLayoutsTab,layout);
        Primary.View.IsDefault=home && Primary.Visible;
        OcrAction.IsDefault=page=="ocr"&&OcrAction.IsEnabled;
        CardLayouts.Save.IsDefault=layout;
        Text("SettingFeedback").Text=(prefs && !layout) || rankedSettings?"更改自动保存":"";
        for(int i=0;i<sections.Length;i++){
            VisibleIf(sectionViews[i],group==i);
            SelectTag(sectionLinks[i],!layout && group==i);
        }
        ordinaryContent.ScrollToTop();
        if(book){
            if(library==null)library=new RuneLibrary((Grid)Element("LibraryView"));
            library.Open();
        }
    }
    void PopulatePreferences(ShortcutSettings s,bool error) {
        currentBookKey=s.bookKey;
        if(!recordingBookKey) DrawBookKey();
        Check("DraftRank").IsChecked=s.draftRankEnabled;
        Check("DraftTeam").IsChecked=s.team; Check("DraftRoutes").IsChecked=s.routes;
        Check("LoadingStats").IsChecked=s.loading; Check("TabStrip").IsChecked=s.tab; Check("ShopPanel").IsChecked=s.shop;
        Check("RankedBpCounter").IsChecked=s.rankedBpCounter; Check("RankedBpRunes").IsChecked=s.rankedBpRunes;
        Check("RankedBpComp").IsChecked=s.rankedBpComp; Check("RankedMatchupCard").IsChecked=s.rankedMatchupCard;
        Check("RankedLedger").IsChecked=s.rankedLedger; Check("RankedAutoUpdate").IsChecked=s.rankedAutoUpdate; Check("RankedSpellStopwatch").IsChecked=s.rankedSpellStopwatch; Check("RankedCustomPractice").IsChecked=s.rankedCustomPractice; Check("RankedStats").IsChecked=s.rankedStats; Check("RankedSgp").IsChecked=s.rankedSgp; Check("RankedJunglerScout").IsChecked=s.rankedJunglerScout;
        SelectTag(Button("CounterSrcDual"),s.rankedCounterSource=="dual");
        SelectTag(Button("CounterSrcQq101"),s.rankedCounterSource=="qq101");
        SelectTag(Button("CounterSrcOpgg"),s.rankedCounterSource=="opgg");
        Button("CounterSrcDual").IsEnabled=Button("CounterSrcQq101").IsEnabled=Button("CounterSrcOpgg").IsEnabled=s.rankedBpCounter;
        SelectTag(Button("FxFull"),s.effect=="full");SelectTag(Button("FxOff"),s.effect=="off");SelectTag(Button("FxStatic"),s.effect=="static");
        Volume.Value=s.volume;
        Volume.IsEnabled=Button("PlaySound").IsEnabled=s.recommendationSound;
        if(audition!=null){audition.Volume=s.volume/100.0; if(!s.recommendationSound)audition.Stop();}
        var label=Text("SettingFeedback");
        label.View.Foreground=Brush(error?"#E49D8A":"#888276");
        label.Text=error?"未能保存，请重试":"更改自动保存";
        choiceLightStatus.Text=s.effect=="off"?"关闭推荐光效，保留胜率与套路信息。":
            "命中套路核心或持有胜率唯一最高时，"+(s.effect=="full"?"播放入场光效，随后显示星光。":"只显示静态提示。");
        try {
            RefreshDraftExample(s);RefreshLayoutExample();RefreshGameExample(s);
        } catch(Exception e) {Program.Log("settings preview: "+e.Message);}
    }
    StackPanel Example(string name,string title) {
        var p=(StackPanel)Element(name);p.Children.Clear();
        var heading=RuneUI.Text(title,12,"#C8AA6E",false); heading.Margin=new Thickness(0,0,0,9);
        p.Children.Add(heading);return p;
    }
    Image Asset(string file,double size) {
        return new Image{Width=size,Height=size,Source=RuneUI.Picture(Path.Combine(Program.Bundle,"dist","assets",file),96),Stretch=Stretch.UniformToFill};
    }
    void RefreshDraftExample(ShortcutSettings s) {
        var row=(StackPanel)Element("TopRankExample");row.Children.Clear();
        foreach(var pair in new[]{new[]{"11","21","#9CDDAA"},new[]{"119","45","#9CDDAA"},new[]{"81","149","#FA9494"}}) {
            var grid=new Grid{Margin=new Thickness(0,0,10,0)};
            grid.Children.Add(Asset("hero/"+pair[0]+".png",40));
            grid.Children.Add(new Border{BorderThickness=new Thickness(s.draftRankFrame?s.draftRankFrameWidth:0),BorderBrush=Brush(pair[2])});
            if(s.draftRankEnabled)grid.Children.Add(new TextBlock{Text=pair[1],FontSize=13,FontWeight=FontWeights.Bold,Foreground=Brush(pair[2]),Background=Brush("#D9010A13"),VerticalAlignment=VerticalAlignment.Bottom,HorizontalAlignment=HorizontalAlignment.Left,Padding=new Thickness(2,0,2,0)});
            row.Children.Add(grid);
        }
        DraftPreview("TeamExample",s.team,"无极剑圣     53.5%    第 21 位","#9CDDAA");
        DraftPreview("RoutesExample",s.routes,"高胜率组合    ·    4 枚核心符文","#F0E6D2");
        DraftPreview("LoadingExample",s.loading,"53.5%    第 21 位","#9CDDAA");
    }
    void DraftPreview(string name,bool enabled,string sample,string ink) {
        var hint=(TextBlock)Element(name);
        hint.Text=enabled?sample:"已隐藏";
        hint.Foreground=Brush(enabled?ink:"#A09B8C");
    }
    string lastStyle;
    internal void RefreshLayoutExample() {
        var name=CardLayouts.SavedName;
        NavCardLayouts.Content=(name.Length==0?"查看版式":name)+"  ›";
        if(lastStyle==name)return;
        var container=Example("CardExample","卡底预览   ·   "+name);
        var source=CardLayouts.SampleArt();
        if(source!=null)container.Children.Add(new Image{Height=242,Source=source,Stretch=Stretch.Uniform});
        lastStyle=name;
    }
    void RefreshGameExample(ShortcutSettings s) {
        var p=Example("GameExample","局内预览");
        p.Children.Add(RuneUI.Text("●  运行中        24   /   23          05:57",15,"#0AC8B9",true));
        if(s.tab)p.Children.Add(RuneUI.Text("Tab     高胜率组合   ·   备选装备",13,"#F0E6D2",true,10));
        if(s.shop) {
            var r=RuneUI.Line();r.Margin=new Thickness(0,9,0,0);
            r.Children.Add(RuneUI.Text("商店   ",13,"#A09B8C",false));
            foreach(var id in new[]{3072,3031,3036,6676,3094,3508}) {
                var icon=Asset("item/"+id+".png",31);icon.Margin=new Thickness(3,0,2,0);r.Children.Add(icon);
            }
            p.Children.Add(r);
        }
    }
    internal void ShowRankedDataStatus(RankedDataStatus status, string error=null, bool keepLedgerNote=false) {
        var summary=Text("RankedDataSummary");
        var staleBanner=Text("RankedSnapshotStaleWarning");
        if(status==null || !String.IsNullOrEmpty(error)) {
            summary.Text="排位数据暂时无法读取";
            summary.View.Foreground=Brush("#E4AE9B");
            Text("RankedLedgerCount").Text="暂无对线记录";
            staleBanner.Text="";
            VisibleIf("RankedSnapshotStaleWarning",false);
            return;
        }
        bool ready=status.counter!=null && status.counter.exists && status.runes!=null && status.runes.exists && status.insights!=null && status.insights.exists;
        string patch=!String.IsNullOrWhiteSpace(status.snapshotPatch)?status.snapshotPatch
            :(status.counter!=null && !String.IsNullOrWhiteSpace(status.counter.patch)?status.counter.patch:"");
        if(!ready) {
            summary.Text="排位数据尚未就绪";
            summary.View.Foreground=Brush("#E4AE9B");
        } else if(status.stale) {
            if(status.staleReason=="behind_client" && !String.IsNullOrWhiteSpace(patch))
                summary.Text="当前为 "+patch+" 数据，检测到游戏已更新";
            else if(!String.IsNullOrWhiteSpace(patch))
                summary.Text="当前为 "+patch+" 数据，建议检查更新";
            else
                summary.Text="排位数据待更新";
            summary.View.Foreground=Brush("#E2B96F");
        } else {
            summary.Text=String.IsNullOrWhiteSpace(patch)?"排位数据已就绪":(patch+" 版本数据已就绪");
            summary.View.Foreground=Brush("#F0E6D2");
        }
        bool showStale=status.stale && !String.IsNullOrWhiteSpace(status.staleMessage);
        staleBanner.Text=showStale?status.staleMessage:"";
        VisibleIf("RankedSnapshotStaleWarning",showStale);
        var l=status.ledger;
        int games=l==null?0:l.games;
        Text("RankedLedgerCount").Text=games>0?("已记录 "+games+" 场排位对线"):"暂无对线记录";
        if(!keepLedgerNote) SetRankedLedgerFeedback(null,false);
    }
    internal void SetRankedLedgerFeedback(string text, bool error=false) {
        var label=Text("RankedLedgerNote");
        if(String.IsNullOrWhiteSpace(text)) {
            label.Text="仅保存在本机，打完排位后自动更新。";
            label.View.Foreground=Brush("#9E988C");
            return;
        }
        label.Text=text;
        label.View.Foreground=Brush(error?"#E49D8A":"#4CD8C8");
    }
    internal void SetRankedSyncState(string text, bool isSyncing, bool isError=false, bool isWarning=false) {
        var label=Text("RankedSyncStatus");
        label.Text=String.IsNullOrWhiteSpace(text)?"空闲时自动保持最新":text;
        label.View.Foreground=Brush(isError?"#E49D8A":isSyncing?"#4CD8C8":isWarning?"#E2B96F":"#9E988C");
        string caption=isSyncing?"暂停更新":"检查更新";
        RankedSyncNow.Content=caption;
        System.Windows.Automation.AutomationProperties.SetName(RankedSyncNow, isSyncing?"暂停排位数据更新":"检查排位数据更新");
    }
    internal void SetRankedPreviewStatus(string text, bool highlight=false, bool error=false) {
        var label=Text("RankedPreviewStatus");
        label.Text=text??"";
        label.View.Foreground=Brush(error?"#E49D8A":highlight?"#4CD8C8":"#9E988C");
        VisibleIf("RankedPreviewStatus",!String.IsNullOrWhiteSpace(text));
    }
    internal void SetCacheCleanerState(string summary, string feedback, bool busy=false, bool highlightSummary=false, bool highlightFeedback=false, bool error=false) {
        var sumLabel = Text("CacheCleanerSummary");
        sumLabel.Text = String.IsNullOrWhiteSpace(summary) ? "当前无需清理，旧版缓存已精简" : summary;
        sumLabel.View.Foreground = Brush(highlightSummary ? "#E8D3A1" : "#F0E6D2");
        if (feedback != null) {
            var fbLabel = Text("CacheCleanerFeedback");
            fbLabel.Text = feedback;
            fbLabel.View.Foreground = Brush(error ? "#E49D8A" : highlightFeedback ? "#4CD8C8" : "#9E988C");
        }
        CleanOldCacheButton.IsEnabled = !busy;
        CleanOldCacheButton.Content = busy ? "正在清理…" : "清理旧版缓存";
    }
    void UpdateUpdaterTokenHintVisibility() {
        var hint = Element("UpdaterTokenHint");
        if (hint != null && UpdaterTokenBox != null)
            hint.Visibility = String.IsNullOrEmpty(UpdaterTokenBox.Password) ? Visibility.Visible : Visibility.Collapsed;
    }
    internal void SetUpdaterConfigState(string repo, bool hasSavedToken, bool clearInput = false) {
        if (UpdaterRepoBox != null && !String.IsNullOrWhiteSpace(repo))
            UpdaterRepoBox.Text = repo;
        if (clearInput && UpdaterTokenBox != null)
            UpdaterTokenBox.Clear();
        var badge = Text("UpdaterTokenBadge");
        badge.Text = hasSavedToken ? "已保存可选口令" : "公开直连（免口令）";
        badge.View.Foreground = Brush(hasSavedToken ? "#4CD8C8" : "#C8AA6E");
        var shell = Element("UpdaterTokenBadgeShell") as Border;
        if (shell != null) {
            shell.Background = Brush(hasSavedToken ? "#0B191A" : "#14120C");
            shell.BorderBrush = Brush(hasSavedToken ? "#1C4043" : "#3B3223");
        }
        var hint = Text("UpdaterTokenHint");
        hint.Text = hasSavedToken ? "已加密保存可选口令（留空保持不变）" : "GitHub 口令（公开版留空即可，仅私有仓库或防限流需填）";
        UpdaterClearTokenButton.IsEnabled = hasSavedToken;
        UpdateUpdaterTokenHintVisibility();
    }
    internal void SetUpdaterStatus(string message, bool isError = false, bool highlight = false,
                                   bool busyCheck = false, bool busyDownload = false,
                                   bool canDownload = false, bool canRestart = false, bool restartBlockedInMatch = false) {
        var label = Text("UpdaterStatusText");
        label.Text = String.IsNullOrWhiteSpace(message) ? "公开版免口令即可检查、下载并校验新版。" : message;
        label.View.Foreground = Brush(isError ? "#E49D8A" : highlight ? "#4CD8C8" : restartBlockedInMatch ? "#E2B96F" : "#D4CEBF");
        UpdaterCheckButton.IsEnabled = !busyCheck && !busyDownload;
        UpdaterCheckButton.Content = busyCheck ? "检查中…" : "检查更新";
        UpdaterSaveConfigButton.IsEnabled = !busyDownload;
        UpdaterDownloadButton.Visibility = canDownload || busyDownload ? Visibility.Visible : Visibility.Collapsed;
        UpdaterDownloadButton.IsEnabled = canDownload && !busyDownload && !busyCheck;
        UpdaterDownloadButton.Content = busyDownload ? "下载校验中…" : "下载并更新";
        UpdaterRestartButton.Visibility = canRestart || restartBlockedInMatch ? Visibility.Visible : Visibility.Collapsed;
        UpdaterRestartButton.IsEnabled = canRestart && !restartBlockedInMatch && !busyDownload;
        if (!busyDownload) VisibleIf("UpdaterProgressRow", false);
    }
    internal void SetUpdaterProgress(long bytesRead, long totalBytes) {
        VisibleIf("UpdaterProgressRow", true);
        var bar = (ProgressBar)Element("UpdaterProgressBar");
        var pctText = Text("UpdaterProgressPercent");
        if (totalBytes > 0) {
            double pct = Math.Max(0.0, Math.Min(100.0, bytesRead * 100.0 / totalBytes));
            bar.IsIndeterminate = false;
            bar.Value = pct;
            double curMb = bytesRead / (1024.0 * 1024.0);
            double totMb = totalBytes / (1024.0 * 1024.0);
            pctText.Text = Math.Round(pct).ToString("0", System.Globalization.CultureInfo.InvariantCulture)
                + "% · " + curMb.ToString("0.1", System.Globalization.CultureInfo.InvariantCulture)
                + "/" + totMb.ToString("0.1", System.Globalization.CultureInfo.InvariantCulture) + " MB";
        } else {
            bar.IsIndeterminate = true;
            double curMb = bytesRead / (1024.0 * 1024.0);
            pctText.Text = curMb.ToString("0.1", System.Globalization.CultureInfo.InvariantCulture) + " MB";
        }
    }
    internal static string FormatRankedLedgerSyncNote(RankedLedgerSyncResult sync, out string ink) {
        ink = "#9E988C";
        if (sync == null) {
            return "本机全部账号 · 纯本地汇总单双排与灵活排位前 14 分钟对线表现";
        }
        bool partial = String.Equals(sync.reason, "partial_timeout", StringComparison.OrdinalIgnoreCase);
        if (partial) {
            ink = "#E2B96F";
            if (sync.updated > 0 && sync.deleted > 0)
                return "本机全部账号 · 同步部分超时，已保存已完成场次（更新 " + sync.updated + " 场，清理 " + sync.deleted + " 场）";
            if (sync.updated > 0)
                return "本机全部账号 · 同步部分超时，已保存已完成场次（更新 " + sync.updated + " 场）";
            if (sync.deleted > 0)
                return "本机全部账号 · 同步部分超时，已保存已完成场次（清理 " + sync.deleted + " 场）";
            return "本机全部账号 · 同步部分超时，已展示已保存的本地记录";
        }
        if (sync.synced) {
            ink = "#4CD8C8";
            if (sync.updated > 0 && sync.deleted > 0)
                return "本机全部账号 · 已同步最新排位（更新 " + sync.updated + " 场，清理 " + sync.deleted + " 场）";
            if (sync.updated > 0)
                return "本机全部账号 · 已同步最新排位（更新 " + sync.updated + " 场）";
            if (sync.deleted > 0)
                return "本机全部账号 · 已同步最新排位（清理 " + sync.deleted + " 场）";
            ink = "#9E988C";
            return "本机全部账号 · 已同步最新排位（无新增）";
        }
        if (String.Equals(sync.reason, "client_unavailable", StringComparison.OrdinalIgnoreCase)) {
            ink = "#E2B96F";
            return "本机全部账号 · 客户端未提权或未连接，暂无法同步";
        }
        if (String.Equals(sync.reason, "in_match", StringComparison.OrdinalIgnoreCase)) {
            ink = "#E2B96F";
            return "本机全部账号 · 对局进行中，已刷新本地记录";
        }
        if (String.Equals(sync.reason, "busy", StringComparison.OrdinalIgnoreCase)) {
            ink = "#E2B96F";
            return "本机全部账号 · 后台正在同步对线记录，请稍后重试";
        }
        if (String.Equals(sync.reason, "rate_limited", StringComparison.OrdinalIgnoreCase)) {
            ink = "#E2B96F";
            return "本机全部账号 · 请求受限，已保留本地记录，请稍后重试";
        }
        if (String.Equals(sync.reason, "db_locked", StringComparison.OrdinalIgnoreCase)) {
            ink = "#E2B96F";
            return "本机全部账号 · 本地账本正在被另一进程写入，请稍后重试";
        }
        if (String.Equals(sync.reason, "partial_error", StringComparison.OrdinalIgnoreCase)) {
            ink = "#E49D8A";
            string pcode = !String.IsNullOrWhiteSpace(sync.errorCode) ? sync.errorCode : "fetch_failed";
            if (sync.updated > 0)
                return "本机全部账号 · 部分对局拉取未完成（" + pcode + "），已保存 " + sync.updated + " 场";
            return "本机全部账号 · 同步未完成（" + pcode + "），已保留本地记录";
        }
        ink = "#E49D8A";
        string code = !String.IsNullOrWhiteSpace(sync.errorCode) ? sync.errorCode : (sync.reason ?? "error");
        return "本机全部账号 · 同步未完成（" + code + "），已展示本地记录";
    }
    internal void ShowRankedLedgerDashboard(RankedLedgerDashboard data, string error=null) {
        var emptyPanel = Element("RankedLedgerEmptyState");
        var contentPanel = Element("RankedLedgerContent");
        var culture = System.Globalization.CultureInfo.InvariantCulture;
        var subtitle = Text("RankedLedgerSubtitle");
        if (subtitle != null) {
            string subInk;
            subtitle.Text = FormatRankedLedgerSyncNote(data != null ? data.syncResult : null, out subInk);
            subtitle.View.Foreground = Brush(subInk);
        }
        if (!String.IsNullOrWhiteSpace(error)) {
            if (subtitle != null) {
                subtitle.Text = error;
                subtitle.View.Foreground = Brush("#E49D8A");
            }
            emptyPanel.Visibility = Visibility.Visible;
            contentPanel.Visibility = Visibility.Collapsed;
            Text("RankedLedgerEmptyTitle").Text = "暂时无法读取对线账本";
            Text("RankedLedgerEmptyBody").Text = "请稍后点击右上角「刷新」重试。";
            return;
        }
        if (data == null || data.empty || data.overview == null || data.overview.totalGames <= 0) {
            emptyPanel.Visibility = Visibility.Visible;
            contentPanel.Visibility = Visibility.Collapsed;
            Text("RankedLedgerEmptyTitle").Text = "尚无排位对线记录";
            Text("RankedLedgerEmptyBody").Text = "完成单双排或灵活排位对局后，助手会自动在本地记录你的前 14 分钟对线表现，打完即可在此复盘天敌、提款机与五分路经济差。";
            return;
        }
        emptyPanel.Visibility = Visibility.Collapsed;
        contentPanel.Visibility = Visibility.Visible;

        var ov = data.overview;
        Text("LedgerStatGames").Text = ov.totalGames + " 场";
        Text("LedgerStatRecord").Text = ov.wins + "胜 " + ov.losses + "负";
        double wrPct = ov.winRate * 100.0;
        var wrLabel = Text("LedgerStatWinRate");
        wrLabel.Text = wrPct.ToString("0.0", culture) + "%";
        wrLabel.View.Foreground = Brush(wrPct >= 52.0 ? "#4CD8C8" : wrPct <= 48.0 ? "#E28B85" : "#F0E6D2");
        Text("LedgerStatWinNote").Text = ov.wins >= ov.losses ? "整体胜多负少" : "仍有上分空间";

        var gLabel = Text("LedgerStatGold14");
        gLabel.Text = (ov.avgGoldDiff14 >= 0 ? "+" : "") + ov.avgGoldDiff14 + "g";
        gLabel.View.Foreground = Brush(ov.avgGoldDiff14 >= 120 ? "#4CD8C8" : ov.avgGoldDiff14 <= -120 ? "#E28B85" : "#E8D3A1");
        Text("LedgerStatCs14").Text = "补刀差 " + (ov.avgCsDiff14 >= 0 ? "+" : "") + ov.avgCsDiff14.ToString("0.0", culture);

        if (ov.timelineGames > 0) {
            Text("LedgerStatKd14").Text = ov.avgKills14.ToString("0.0", culture) + " / " + ov.avgDeaths14.ToString("0.0", culture);
            Text("LedgerStatKdNote").Text = "基于 " + ov.timelineGames + " 场详细对线";
        } else {
            Text("LedgerStatKd14").Text = "— / —";
            Text("LedgerStatKdNote").Text = "暂无 14 分钟实测击杀";
        }

        RenderLedgerTrendStrip(data.recentMatches);
        RenderLedgerRankList((StackPanel)Element("LedgerNemesisList"), data.nemesisTop5, true);
        RenderLedgerRankList((StackPanel)Element("LedgerPreyList"), data.preyTop5, false);
        RenderLedgerLaneBars(data.laneBreakdown);
    }
    void RenderLedgerTrendStrip(RankedLedgerRecentMatch[] matches) {
        var host = (Grid)Element("LedgerTrendStrip");
        host.Children.Clear();
        host.ColumnDefinitions.Clear();
        if (matches == null || matches.Length == 0) return;
        // Show chronologically left-to-right (oldest -> newest on right) for natural trend reading.
        int count = Math.Min(20, matches.Length);
        int maxAbs = 500;
        for (int i = 0; i < count; i++) {
            int a = Math.Abs(matches[i].goldDiff14);
            if (a > maxAbs) maxAbs = a;
        }
        // Center horizontal zero-axis rule
        var zeroLine = new Border {
            Height = 1,
            Background = Brush("#262A34"),
            VerticalAlignment = VerticalAlignment.Center,
            IsHitTestVisible = false
        };
        for (int col = 0; col < 20; col++) {
            host.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        }
        Grid.SetColumnSpan(zeroLine, 20);
        host.Children.Add(zeroLine);

        int startCol = 20 - count;
        for (int i = 0; i < count; i++) {
            var item = matches[count - 1 - i];
            int colIdx = startCol + i;
            double ratio = Math.Min(1.0, Math.Abs(item.goldDiff14) / (double)maxAbs);
            double barH = Math.Max(6.0, Math.Round(6.0 + ratio * 18.0));
            bool posGold = item.goldDiff14 >= 0;
            string barColor = item.win ? "#2BC4B3" : "#D96868";
            var cell = new Grid { Margin = new Thickness(2.5, 0, 2.5, 0), Background = Brushes.Transparent };
            cell.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
            cell.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
            var bar = new Border {
                Height = barH,
                CornerRadius = posGold ? new CornerRadius(3, 3, 1, 1) : new CornerRadius(1, 1, 3, 3),
                Background = Brush(barColor),
                Opacity = item.win ? 0.92 : 0.88,
                VerticalAlignment = posGold ? VerticalAlignment.Bottom : VerticalAlignment.Top,
                Margin = posGold ? new Thickness(0, 0, 0, 1) : new Thickness(0, 1, 0, 0)
            };
            Grid.SetRow(bar, posGold ? 0 : 1);
            cell.Children.Add(bar);
            string gTxt = (item.goldDiff14 >= 0 ? "+" : "") + item.goldDiff14 + "g";
            cell.ToolTip = (item.myChampionName ?? "") + " vs " + (item.enemyChampionName ?? "")
                + "  ·  " + (item.laneLabel ?? "")
                + "  ·  " + (item.win ? "胜" : "负")
                + "  ·  14m " + gTxt;
            Grid.SetColumn(cell, colIdx);
            host.Children.Add(cell);
        }
    }
    void RenderLedgerRankList(StackPanel host, RankedLedgerEnemyRank[] items, bool isNemesis) {
        host.Children.Clear();
        if (items == null || items.Length == 0) {
            host.Children.Add(new TextBlock {
                Text = isNemesis ? "暂无明显吃亏的对位英雄" : "暂无明显领先的对位英雄",
                FontSize = 12,
                Foreground = Brush("#7A756B"),
                Margin = new Thickness(0, 6, 0, 6)
            });
            return;
        }
        int limit = Math.Min(5, items.Length);
        for (int i = 0; i < limit; i++) {
            var it = items[i];
            var row = new Grid { Margin = new Thickness(0, i == 0 ? 0 : 2.5, 0, 0), MinHeight = 20 };
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(22) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(66) });

            var rankBadge = new Border {
                Width = 17, Height = 17, CornerRadius = new CornerRadius(4),
                Background = Brush(i == 0 ? (isNemesis ? "#2A1518" : "#112826") : "#13161C"),
                BorderBrush = Brush(i == 0 ? (isNemesis ? "#70363A" : "#256660") : "#232730"),
                BorderThickness = new Thickness(1),
                HorizontalAlignment = HorizontalAlignment.Left,
                VerticalAlignment = VerticalAlignment.Center
            };
            rankBadge.Child = new TextBlock {
                Text = (i + 1).ToString(),
                FontSize = 10.5, FontWeight = FontWeights.SemiBold,
                Foreground = Brush(i == 0 ? (isNemesis ? "#E28B85" : "#5CD4C4") : "#A8A296"),
                HorizontalAlignment = HorizontalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Center,
                LineHeight = 13
            };
            Grid.SetColumn(rankBadge, 0);
            row.Children.Add(rankBadge);

            var nameStack = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            nameStack.Children.Add(new TextBlock {
                Text = it.championName ?? ("#" + it.championId),
                FontSize = 12.5, FontWeight = FontWeights.SemiBold,
                Foreground = Brush("#F0E6D2"),
                VerticalAlignment = VerticalAlignment.Center
            });
            if (!String.IsNullOrWhiteSpace(it.laneLabel)) {
                nameStack.Children.Add(new TextBlock {
                    Text = it.laneLabel,
                    FontSize = 10.5,
                    Foreground = Brush("#8C867B"),
                    Margin = new Thickness(6, 0, 0, 0),
                    VerticalAlignment = VerticalAlignment.Center
                });
            }
            Grid.SetColumn(nameStack, 1);
            row.Children.Add(nameStack);

            var rec = new TextBlock {
                Text = it.wins + "胜" + it.losses + "负",
                FontSize = 11.5,
                Foreground = Brush("#9E988C"),
                Margin = new Thickness(6, 0, 8, 0),
                VerticalAlignment = VerticalAlignment.Center
            };
            Grid.SetColumn(rec, 2);
            row.Children.Add(rec);

            var goldTxt = new TextBlock {
                Text = (it.avgGoldDiff14 >= 0 ? "+" : "") + it.avgGoldDiff14 + "g",
                FontSize = 12.5, FontWeight = FontWeights.Bold,
                Foreground = Brush(isNemesis ? "#E28B85" : "#4CD8C8"),
                TextAlignment = TextAlignment.Right,
                VerticalAlignment = VerticalAlignment.Center
            };
            Grid.SetColumn(goldTxt, 3);
            row.Children.Add(goldTxt);
            host.Children.Add(row);
        }
    }
    void RenderLedgerLaneBars(RankedLedgerLaneStat[] lanes) {
        var host = (StackPanel)Element("LedgerLaneBars");
        host.Children.Clear();
        if (lanes == null || lanes.Length == 0) return;
        int maxAbs = 400;
        foreach (var ln in lanes) {
            if (ln != null && ln.games > 0) {
                int a = Math.Abs(ln.avgGoldDiff14);
                if (a > maxAbs) maxAbs = a;
            }
        }
        var culture = System.Globalization.CultureInfo.InvariantCulture;
        for (int i = 0; i < lanes.Length; i++) {
            var ln = lanes[i];
            if (ln == null) continue;
            var row = new Grid { Margin = new Thickness(0, i == 0 ? 0 : 2.5, 0, 0), Height = 19 };
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(46) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(76) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(68) });

            var lbl = new TextBlock {
                Text = ln.laneLabel ?? ln.lane,
                FontSize = 12.5, FontWeight = FontWeights.SemiBold,
                Foreground = Brush(ln.games > 0 ? "#F0E6D2" : "#6F6A60"),
                VerticalAlignment = VerticalAlignment.Center
            };
            Grid.SetColumn(lbl, 0);
            row.Children.Add(lbl);

            var meta = new TextBlock {
                Text = ln.games > 0 ? (ln.games + "场 " + (ln.winRate * 100.0).ToString("0", culture) + "%") : "暂无记录",
                FontSize = 11,
                Foreground = Brush(ln.games > 0 ? "#9E988C" : "#5F5B53"),
                VerticalAlignment = VerticalAlignment.Center
            };
            Grid.SetColumn(meta, 1);
            row.Children.Add(meta);

            // Diverging horizontal bar around center zero line
            var barTrack = new Grid { Height = 10, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(6, 0, 8, 0) };
            barTrack.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            barTrack.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1) });
            barTrack.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            var trackBg = new Border { Background = Brush("#11141B"), CornerRadius = new CornerRadius(4), BorderBrush = Brush("#1E222B"), BorderThickness = new Thickness(1) };
            Grid.SetColumnSpan(trackBg, 3);
            barTrack.Children.Add(trackBg);
            var axis = new Border { Background = Brush("#5A4D33"), Width = 1 };
            Grid.SetColumn(axis, 1);
            barTrack.Children.Add(axis);

            if (ln.games > 0 && ln.avgGoldDiff14 != 0) {
                double frac = Math.Min(1.0, Math.Abs(ln.avgGoldDiff14) / (double)maxAbs);
                var sub = new Grid { Margin = new Thickness(1) };
                if (ln.avgGoldDiff14 > 0) {
                    sub.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(Math.Max(0.06, frac), GridUnitType.Star) });
                    sub.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(Math.Max(0.0, 1.0 - Math.Max(0.06, frac)), GridUnitType.Star) });
                    var fill = new Border { Background = Brush("#2BC4B3"), CornerRadius = new CornerRadius(0, 3, 3, 0) };
                    Grid.SetColumn(fill, 0);
                    sub.Children.Add(fill);
                    Grid.SetColumn(sub, 2);
                } else {
                    sub.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(Math.Max(0.0, 1.0 - Math.Max(0.06, frac)), GridUnitType.Star) });
                    sub.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(Math.Max(0.06, frac), GridUnitType.Star) });
                    var fill = new Border { Background = Brush("#D96868"), CornerRadius = new CornerRadius(3, 0, 0, 3) };
                    Grid.SetColumn(fill, 1);
                    sub.Children.Add(fill);
                    Grid.SetColumn(sub, 0);
                }
                barTrack.Children.Add(sub);
            }
            Grid.SetColumn(barTrack, 2);
            row.Children.Add(barTrack);

            var gVal = new TextBlock {
                Text = ln.games > 0 ? ((ln.avgGoldDiff14 >= 0 ? "+" : "") + ln.avgGoldDiff14 + "g") : "—",
                FontSize = 12, FontWeight = FontWeights.SemiBold,
                Foreground = Brush(ln.games <= 0 ? "#6F6A60" : (ln.avgGoldDiff14 >= 80 ? "#4CD8C8" : ln.avgGoldDiff14 <= -80 ? "#E28B85" : "#E8D3A1")),
                TextAlignment = TextAlignment.Right,
                VerticalAlignment = VerticalAlignment.Center
            };
            Grid.SetColumn(gVal, 3);
            row.Children.Add(gVal);
            host.Children.Add(row);
        }
    }
}
