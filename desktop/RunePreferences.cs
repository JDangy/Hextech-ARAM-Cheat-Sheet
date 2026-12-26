using System;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;

internal sealed partial class LeagueSkin {
    internal Button NavLibrary, NavDatabase, NavSettings, NavRanked, NavRankedSettings, NavRankedPreview, NavCardLayoutsTab, ButtonForData;
    internal Button QuickRankedSettings, QuickRankedPreview, QuickAramDatabase, QuickAramSettings;
    internal Button RankedClearLedger, RankedSyncNow;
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
    void InitialisePages() {
        NavSettings=Button("NavSettings"); NavDatabase=NavLibrary=Button("NavDatabase"); ButtonForData=Button("NavData");
        NavRanked=NavRankedSettings=Button("NavRanked"); NavRankedPreview=Button("NavRankedPreview");
        NavCardLayoutsTab=Button("NavCardLayoutsTab");
        QuickRankedSettings=Button("QuickRankedSettings"); QuickRankedPreview=Button("QuickRankedPreview");
        QuickAramDatabase=Button("QuickAramDatabase"); QuickAramSettings=Button("QuickAramSettings");
        RankedClearLedger=Button("RankedClearLedger"); RankedSyncNow=Button("RankedSyncNow");
        PreviewRankedBp=Button("PreviewRankedBp"); PreviewRankedLoading=Button("PreviewRankedLoading");
        PreviewRankedIngame=Button("PreviewRankedIngame"); PreviewRankedStop=Button("PreviewRankedStop");
        RestartAsAdmin=Button("RestartAsAdmin"); RankedRestartAsAdmin=Button("RankedRestartAsAdmin");
        sectionLinks=new[]{Button("NavDraft"),NavChoiceLight,NavGameBadge};
        NavSettings.Click+=delegate{ ShowPage("draft"); };
        NavRanked.Click+=delegate{ ShowPage("ranked-settings"); };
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
        Button("ResetGame").Click+=delegate{ Change(s=>{s.tab=s.shop=true;}); };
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
        bool rankedSettings=page=="ranked-settings", rankedPreview=page=="ranked-preview";
        bool ranked=rankedSettings || rankedPreview;
        bool diag=!home && !prefs && !book && !ranked;
        CurrentPage=page;
        if(audition!=null)audition.Stop();
        SelectTag(NavStatus,home);SelectTag(NavSettings,prefs);SelectTag(NavDatabase,book);
        SelectTag(NavRanked,rankedSettings);SelectTag(NavRankedPreview,rankedPreview);
        SelectTag(Button("NavDiagnostics"),diag);
        Element("MainContent").VerticalAlignment=home?VerticalAlignment.Center:VerticalAlignment.Top;
        VisibleIf("SettingsBar",prefs); VisibleIf("DiagnosticsBar",diag);
        VisibleIf("PageBreadcrumb",!prefs && !diag);
        if(!prefs && !diag) {
            Text("PageBreadcrumb").Text=home?"概览  /  运行总览":
                rankedSettings?"排位模式  /  排位设置":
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
}
