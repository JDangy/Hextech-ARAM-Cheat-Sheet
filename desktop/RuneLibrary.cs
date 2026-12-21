using System;
using System.Linq;
using System.Collections.Generic;
using System.IO;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Threading;

internal sealed partial class LeagueSkin {
    // Only the visible desktop needs the catalog. Tray-only sessions stay lazy.
    internal void PrepareLibrary(){
        if(library==null)library=new RuneLibrary((Grid)Element("LibraryView"));
        library.WarmUp();
    }
}

internal static class RuneUI {
    internal const string Gold="#C8AA6E", White="#F0E6D2", Muted="#A09B8C", Teal="#77D3C6", LineColor="#1AF0E6D2";
    static readonly Dictionary<string,SolidColorBrush> brushes=new Dictionary<string,SolidColorBrush>();
    internal static SolidColorBrush Ink(string hex) {
        SolidColorBrush b;
        if(!brushes.TryGetValue(hex,out b)){
            b=(SolidColorBrush)new BrushConverter().ConvertFromString(hex);b.Freeze();brushes.Add(hex,b);
        }
        return b;
    }
    internal static ImageSource Picture(string path,int width) {
        try{
            using(var file=File.OpenRead(path)){
                var b=new BitmapImage();b.BeginInit();b.CacheOption=BitmapCacheOption.OnLoad;b.DecodePixelWidth=width;
                b.StreamSource=file;b.EndInit();b.Freeze();return b;
            }
        }catch(Exception){return null;}
    }
    internal static TextBlock Text(string text,double size=13,string color=White,bool bold=false,int top=0){
        return new TextBlock{Text=text,FontSize=size,LineHeight=size==25?34:size==12?16:Math.Ceiling(size*1.5),Foreground=Ink(color),
            FontWeight=bold?FontWeights.Bold:FontWeights.Normal,VerticalAlignment=VerticalAlignment.Center,
            Margin=new Thickness(0,top,0,0),TextTrimming=TextTrimming.CharacterEllipsis};
    }
    internal static StackPanel Line() { return new StackPanel{Orientation=Orientation.Horizontal}; }
    internal static Grid Row(params double[] widths) {
        var g=new Grid();
        foreach(double w in widths)g.ColumnDefinitions.Add(new ColumnDefinition{Width=w<0?new GridLength(-w,GridUnitType.Star):w==0?GridLength.Auto:new GridLength(w)});
        return g;
    }
    internal static void Put(Grid g,UIElement child,int column=0,int row=0){
        Grid.SetColumn(child,column);Grid.SetRow(child,row);g.Children.Add(child);
    }
    internal static Border Rule(int top=9,int bottom=9) {
        return new Border{Height=1,Background=Ink(LineColor),Margin=new Thickness(0,top,0,bottom)};
    }
    internal static Border Icon(RuneEntry e,int size) {
        string color=e==null?"#5B5A56":"#785A28";
        var box=new Border{Width=size,Height=size,BorderBrush=Ink(color),BorderThickness=new Thickness(1),Background=Ink("#010A13"),VerticalAlignment=VerticalAlignment.Center};
        if(e!=null) {
            var image=new Image{Stretch=Stretch.UniformToFill};
            e.BindIcon(image);box.Child=image;
            box.ToolTip=e.Name+(string.IsNullOrEmpty(e.Description)?"":"\n"+e.Description);
        }
        return box;
    }
    internal static TextBox Field(int max,string hint) {
        var b=new TextBox{Background=Ink("#010A13"),Foreground=Ink(White),BorderBrush=Ink("#785A28"),BorderThickness=new Thickness(1),
            FontSize=15,Padding=new Thickness(8,3,8,3),MaxLength=max,Height=34,VerticalContentAlignment=VerticalAlignment.Center,
            SelectionBrush=Ink("#0AC8B9"),CaretBrush=Ink(White),ToolTip=hint};
        System.Windows.Automation.AutomationProperties.SetName(b,hint);
        return b;
    }
}

internal sealed partial class RuneLibrary {
    const string White=RuneUI.White, Gold=RuneUI.Gold, Muted=RuneUI.Muted, Teal=RuneUI.Teal;
    readonly Grid view;
    readonly StackPanel results=new StackPanel(), content=new StackPanel();
    readonly ScrollViewer listScroll=new ScrollViewer();
    readonly DockPanel right=new DockPanel{Margin=new Thickness(17,0,0,0)};
    readonly TextBox query=RuneUI.Field(70,"搜索");
    readonly TextBlock placeholder=RuneUI.Text("",13,Muted), count=RuneUI.Text("",12,Muted);
    readonly TextBlock legend=RuneUI.Text("",12,Muted);
    const string RateGap="胜率差 = 持有该符文时的胜率 − 该英雄整体胜率，单位为百分点";
    readonly List<Button> tabs=new List<Button>();
    readonly string[] captions={"英雄","符文"};
    RuneLibraryData data;
    string revision;
    Task<RuneLibraryData> pending;
    string pendingKey;
    int mode,selectedHero,selectedRune;
    Button addRoute;
    bool busy,blockChange;
    string sampleLegend;
    readonly Dictionary<string,ImageSource> artCache=new Dictionary<string,ImageSource>();
    readonly Queue<string> artOrder=new Queue<string>();
    int bannerRequest;
    string routeId="";
    List<Action> entries;
    int drawn;
    internal RuneLibrary(Grid host){view=host;}
    static TextBlock Txt(string t,double size=13,string color=White,bool bold=false,int top=0) {return RuneUI.Text(t,size,color,bold,top);}
    static void Put(Grid g,UIElement e,int c=0,int r=0){RuneUI.Put(g,e,c,r);}
    static TextBlock Note(string t,string color=Muted,int margin=5) {
        var v=Txt(t,13,color,false,margin);v.TextWrapping=TextWrapping.Wrap;return v;
    }
    Button B(object child,Action click,string id="",bool accent=false,bool plain=false){
        var b=new Button{Content=child,Style=(Style)view.FindResource("Action"),Name=id};
        if(!accent){b.Background=Brushes.Transparent;b.BorderBrush=RuneUI.Ink("#785A28");}
        if(plain){b.Background=Brushes.Transparent;b.BorderThickness=new Thickness(0);b.Padding=new Thickness(4,2,4,2);}
        b.Click+=delegate{click();};return b;
    }
    Button Link(string title,Action click,bool selected,string id="") {
        var b=new Button{Content=title,Style=(Style)view.FindResource("Nav"),Name=id,Margin=new Thickness(0,2,0,2)};
        b.Click+=delegate{click();};
        b.Tag=selected?"selected":"";
        return b;
    }
    internal bool WarmUp(){
        if(busy || edit!=null)return false;
        string bundle=Program.Bundle,profile=Program.Profile;
        string key=RuneLibraryData.CurrentKey(bundle,profile);
        if(revision==key)return true;
        if(pending!=null && pendingKey==key && !pending.IsFaulted)return false;
        pendingKey=key;
        pending=Task.Run(delegate{
            var catalog=RuneLibraryData.Load(bundle,profile);
            // Let the first screen become interactive while portraits decode.
            foreach(var hero in catalog.Heroes.Values.OrderByDescending(e=>e.Wr).Take(32)){
                hero.QueueIcon();
            }
            return catalog;
        });
        return false;
    }
    internal void Open(bool navigate=true) {
        if(busy || edit!=null)return;
        if(WarmUp()){
            if(unreadable)LoadMine();
            if(navigate)Switch(0);
            return;
        }
        busy=true;
        if(pending.IsCompleted){CompleteOpen(navigate);return;}
        DispatcherTimer hint=null;
        if(data==null){
            view.Children.Clear();
            hint=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(250)};
            hint.Tick+=delegate{
                hint.Stop();
                if(pending==null || pending.IsCompleted)return;
                var loading=Txt("正在打开数据库…",15,Gold,true);loading.HorizontalAlignment=HorizontalAlignment.Center;
                view.Children.Add(loading);
            };
            hint.Start();
        }
        pending.ContinueWith(t=>view.Dispatcher.BeginInvoke(new Action(delegate{
            if(hint!=null)hint.Stop();
            CompleteOpen(navigate);
        })));
    }
    void CompleteOpen(bool navigate){
        busy=false;
        if(edit!=null)return;
        var task=pending;pending=null;
        // An update may have atomically replaced the snapshot while it was loading.
        if(pendingKey!=RuneLibraryData.CurrentKey(Program.Bundle,Program.Profile)){
            Open(navigate);return;
        }
        try{
            var catalog=task.GetAwaiter().GetResult();
            tags=catalog.Runes.Values.SelectMany(r=>r.Tags).GroupBy(k=>k).OrderByDescending(g=>g.Count()).ThenBy(g=>g.Key).Select(g=>g.Key).ToArray();
            data=catalog;
            heroPicker=runePicker=null;
            heroPairs=runePairs=null;
            LoadMine();
            sampleLegend="    !  不足 "+data.Threshold+" 人次    —  无记录";
            source.ToolTip="国服 "+data.Patch+"  ·  第 "+data.Sequence+" 期    "+data.Snapshot;
            if(tabs.Count==0)Create();
            else if(navigate)Switch(0);
            else {
                if(!data.Heroes.ContainsKey(selectedHero))selectedHero=0;
                if(!data.Runes.ContainsKey(selectedRune))selectedRune=0;
                if(!tags.Contains(tag))tag="";
                if(picking)OpenPicker();else ClosePicker();
            }
            revision=pendingKey;
        }catch(Exception e) {
            Program.Log("library: "+e);
            if(revision!=null){
                legend.Text="更新未完成，仍显示第 "+data.Sequence+" 期数据";
                return;
            }
            data=null;view.Children.Clear();
            var box=new StackPanel{VerticalAlignment=VerticalAlignment.Center,HorizontalAlignment=HorizontalAlignment.Center};
            box.Children.Add(Txt("数据库暂时无法打开",16,Gold,true));
            box.Children.Add(B("重试",()=>Open()));view.Children.Add(box);
        }
    }
    readonly TextBox find=RuneUI.Field(70,"查找");
    readonly TextBlock findHint=Txt("",13,Muted);
    readonly Grid stage=new Grid(),top=RuneUI.Row(152,-1,215,0);
    readonly StackPanel filterRow=RuneUI.Line();
    readonly DockPanel side=new DockPanel{Margin=new Thickness(0,0,14,0)};
    readonly string[] roles={"全部","战士","法师","刺客","坦克","射手","辅助"};
    readonly string[] tiers={"全部","棱彩","金色","银色"};
    readonly UniformGrid strip=new UniformGrid{Rows=1};
    Button togglePicker;
    bool picking;
    int role,grade,pairTier,reverseRole;
    string tag="",heroSort="胜率",runeSort="持有人次";
    string[] tags;
    readonly TextBlock source=Txt("czgreat/aramhex-data  ·  CC BY-NC 4.0",12,Muted);
    void Create(){
        view.Children.Clear();view.RowDefinitions.Clear();
        foreach(int h in new[]{54,-1,26})view.RowDefinitions.Add(new RowDefinition{Height=h<0?new GridLength(1,GridUnitType.Star):new GridLength(h)});
        var nav=RuneUI.Line();nav.VerticalAlignment=VerticalAlignment.Center;
        for(int i=0;i<captions.Length;i++){
            int k=i;var b=Link(captions[k],()=>Switch(k),false,"LibrarySection"+i);
            tabs.Add(b);nav.Children.Add(b);
        }
        Put(top,nav);Put(top,filterRow,1);
        find.Name="LibrarySearch";
        Put(top,SearchBox(find,findHint,"ClearLibrarySearch"),2);
        togglePicker=B("选择英雄",delegate{if(picking)ClosePicker();else OpenPicker();},"OpenPicker",true);
        togglePicker.Width=93;
        togglePicker.Padding=new Thickness(7,3,7,3);togglePicker.FontSize=14;
        togglePicker.Margin=new Thickness(10,0,0,0);togglePicker.VerticalAlignment=VerticalAlignment.Center;Put(top,togglePicker,3);
        Put(view,top);Put(view,stage,0,1);
        find.TextChanged+=delegate{
            findHint.Visibility=find.Text.Length==0?Visibility.Visible:Visibility.Collapsed;
            if(!blockChange)OpenPicker();
        };
        find.PreviewKeyDown+=delegate(object sender,System.Windows.Input.KeyEventArgs e){
            if(e.Key==System.Windows.Input.Key.Escape && picking){ClosePicker();e.Handled=true;}
            else if(e.Key==System.Windows.Input.Key.Enter && picking && firstChoice!=null){SelectEntry(firstChoice);e.Handled=true;}
        };
        addRoute=B("＋ 新建",()=>BeginEdit(null,false),"NewRoute",false,true);
        addRoute.ToolTip="新建个人套路";addRoute.Foreground=RuneUI.Ink(Gold);
        query.Name="LibraryQuery";var search=SearchBox(query,placeholder,"ClearSearch");
        DockPanel.SetDock(search,Dock.Top);side.Children.Add(search);
        count.Margin=new Thickness(1,7,0,5); DockPanel.SetDock(count,Dock.Top);side.Children.Add(count);
        listScroll.Name="LibraryResults";listScroll.Content=results;side.Children.Add(listScroll);
        listScroll.HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled;
        listScroll.VerticalScrollBarVisibility=ScrollBarVisibility.Auto;
        listScroll.HorizontalContentAlignment=HorizontalAlignment.Stretch;listScroll.Focusable=false;
        listScroll.ScrollChanged+=delegate{if(listScroll.VerticalOffset+listScroll.ViewportHeight>=listScroll.ExtentHeight-80)More();};
        query.TextChanged+=delegate{if(!blockChange)Refresh();};
        var foot=RuneUI.Row(-1,0);
        Put(foot,legend);
        Put(foot,source,1);Put(view,foot,0,2);
        Switch(0);
    }
    Grid SearchBox(TextBox field,TextBlock hint,string id){
        var box=RuneUI.Row(-1,30);
        field.Padding=new Thickness(8,2,27,2);Grid.SetColumnSpan(field,2);Put(box,field);
        hint.IsHitTestVisible=false;hint.Margin=new Thickness(10,0,0,0);Put(box,hint);
        var clear=B("×",delegate{field.Clear();field.Focus();},id,false,true);Put(box,clear,1);
        clear.Visibility=field.Text==""?Visibility.Collapsed:Visibility.Visible;
        field.TextChanged+=delegate{clear.Visibility=field.Text==""?Visibility.Collapsed:Visibility.Visible;};
        return box;
    }
    Button Option(string text,bool selected,Action click,string id="",int size=13) {
        var b=B(Txt(text,size),click,id,false,true);
        b.Padding=new Thickness(8,0,8,0);b.VerticalAlignment=VerticalAlignment.Center;
        SetOption(b,selected);
        return b;
    }
    static void SetOption(Button b,bool selected) {
        if((string)b.Tag==(selected?"selected":""))return;
        var label=(TextBlock)b.Content;
        label.FontWeight=selected?FontWeights.Bold:FontWeights.Normal;
        label.Foreground=RuneUI.Ink(selected?White:Gold);
        b.Background=RuneUI.Ink(selected?"#1AC8AA6E":"#00000000");
        b.BorderBrush=RuneUI.Ink(selected?Gold:"#00000000");b.BorderThickness=new Thickness(0,0,0,selected?2:0);
        b.Tag=selected?"selected":"";
    }
    void Segments(Panel p,string[] labels,int selected,string prefix,Action<int> action){
        if(p.Children.Count==labels.Length && ((Button)p.Children[0]).Name==prefix+"0"){
            for(int i=0;i<labels.Length;i++)SetOption((Button)p.Children[i],selected==i);
            return;
        }
        p.Children.Clear();
        for(int i=0;i<labels.Length;i++){
            int k=i;p.Children.Add(Option(labels[i],selected==i,()=>action(k),prefix+i));
        }
    }
    void Filters(){
        if(mode==0)Segments(filterRow,roles,role,"Role",delegate(int i){if(!picking || role!=i){role=i;OpenPicker();}});
        else Segments(filterRow,tiers,grade,"Tier",delegate(int i){if(!picking || grade!=i){grade=i;OpenPicker();}});
        togglePicker.Visibility=mode==0 && picking && selectedHero==0 ? Visibility.Collapsed : Visibility.Visible;
        togglePicker.Content=picking?(mode==0?"返回英雄":selectedRune>0?"返回符文":"重置筛选"):(mode==0?"选择英雄":"选择符文");
    }
    void Switch(int target){
        if(edit!=null)return;
        if(target==0)selectedHero=0;
        if(!data.Runes.ContainsKey(selectedRune))selectedRune=0;
        mode=target;role=grade=pairTier=reverseRole=0;tag="";picking=false;
        for(int i=0;i<tabs.Count;i++)tabs[i].Tag=mode==i?"selected":"";
        findHint.Text=mode==0?"英雄名、称号或别名":"符文名、机制或效果";
        System.Windows.Automation.AutomationProperties.SetName(find,findHint.Text);
        ClearFind();OpenPicker();
    }
    void ClearFind(){blockChange=true;find.Clear();blockChange=false;}
    void ClosePicker(){
        ClearFind();role=grade=0;tag="";
        if((mode==0?selectedHero:selectedRune)==0){OpenPicker();return;}
        picking=false;Filters();
        if(mode==0)ShowHero(data.Heroes[selectedHero]);else ShowRune(data.Runes[selectedRune]);
    }
    void SelectEntry(RuneEntry e){
        if(mode==0)selectedHero=e.Id;else selectedRune=e.Id;
        pairTier=reverseRole=0;
        picking=false;ClearFind();role=grade=0;tag="";Filters();
        if(mode==0)ShowHero(e);else ShowRune(e);
    }
    void Jump(RuneEntry e,bool toRune){
        mode=toRune?1:0;role=grade=pairTier=reverseRole=0;tag="";
        for(int i=0;i<tabs.Count;i++)tabs[i].Tag=mode==i?"selected":"";
        findHint.Text=toRune?"符文名、机制或效果":"英雄名、称号或别名";
        System.Windows.Automation.AutomationProperties.SetName(find,findHint.Text);
        SelectEntry(e);
    }
    static bool MatchRune(RuneEntry e,string q){
        return Match(q,e.Name,e.Alias,e.Tier,e.Description,e.Id.ToString())||Match(q,e.Tags)||Match(q,e.Keywords);
    }
    static bool MatchHero(RuneEntry e,string q){
        return Match(q,e.Name,e.Alias,e.Title,e.Id.ToString())||Match(q,e.Roles)||Match(q,e.Keywords);
    }
    static bool Match(string q,params string[] fields) {return q.Length==0 || fields.Any(s=>s!=null&&s.IndexOf(q,StringComparison.OrdinalIgnoreCase)>=0);}
    static string Percent(double v){return (v*100).ToString("0.0")+"%";}
    static string Games(int n){return n>=10000?(n/10000.0).ToString("0.0")+" 万":n.ToString("N0");}
    RuneEntry firstChoice;
    void ClearStage(){
        ++bannerRequest;
        legend.Text="符文胜率按结算时持有统计"+sampleLegend;
        foreach(FrameworkElement old in new FrameworkElement[]{strip,right,side,addRoute}){
            var owner=old.Parent as Panel;if(owner!=null)owner.Children.Remove(old);
        }
        stage.Children.Clear();stage.ColumnDefinitions.Clear();stage.RowDefinitions.Clear();
        right.Children.Clear();content.Children.Clear();strip.Children.Clear();
    }
    static void AddRows(Grid g,params int[] heights){
        foreach(int h in heights)g.RowDefinitions.Add(new RowDefinition{Height=h<0?new GridLength(1,GridUnitType.Star):h==0?GridLength.Auto:new GridLength(h)});
    }
    void Page(){
        // The editor alone needs a persistent list of choices.
        ClearStage();
        top.IsEnabled=false;
        var panels=RuneUI.Row(263,1,-1);
        Put(stage,panels);Put(panels,side);Put(panels,new Border{Background=RuneUI.Ink(RuneUI.LineColor)},1);
        Put(panels,right,2);right.Children.Add(content);
    }
    void Search(string hint,string initial=""){
        blockChange=true;placeholder.Text=hint;query.Text=initial;blockChange=false;
        System.Windows.Automation.AutomationProperties.SetName(query,hint);Refresh();
    }
    void Refresh(){
        string q=query.Text.Trim();
        placeholder.Visibility=q.Length==0?Visibility.Visible:Visibility.Collapsed;
        results.Children.Clear();entries=new List<Action>();drawn=0;listScroll.ScrollToTop();
        EditorOptions(q);count.Text=selectionTitle+"   ·   "+entries.Count;
        if(entries.Count==0)results.Children.Add(Note("试试其他关键词"));
        More();
    }
    void More() {
        if(entries==null)return;
        int to=Math.Min(entries.Count,drawn+25);
        while(drawn<to)entries[drawn++]();
    }
    void SelectResult(Button b,bool selected){
        b.Tag=selected?"selected":"";
    }
    // Same rank thresholds and colors as draft_attached.rank_ink.
    string HeroInk(RuneEntry hero) {
        int n=data.Heroes.Count;
        if(hero.Games<=0 || hero.Rank<1 || hero.Rank>n)return Muted;
        int value=100*hero.Rank;
        return value<=10*n?"#62FF82":value<=30*n?"#9CDDAA":value<=70*n?"#F6C350":value<=90*n?"#FA9494":"#EB5153";
    }
    void AddResult(RuneEntry e,string title,string sub,string number,bool active,Action select) {
        var row=RuneUI.Row(43,-1,0);
        Put(row,RuneUI.Icon(e,34));
        var desc=new StackPanel{VerticalAlignment=VerticalAlignment.Center};
        desc.Children.Add(Txt(title,15,White,true));desc.Children.Add(Txt(sub,12,Muted));
        Put(row,desc,1);
        bool isHero=number.EndsWith("%") && !String.IsNullOrEmpty(e.SplashPath);
        Put(row,Txt(number,13,isHero?HeroInk(e):Gold,true),2);
        var b=B(row,select);
        b.Style=(Style)view.FindResource("Nav");
        b.ClearValue(Control.BackgroundProperty);b.ClearValue(Control.BorderBrushProperty);
        b.Margin=new Thickness(0,2,0,2);
        b.DataContext=e;b.ToolTip=title+"   "+sub;b.Height=54;
        row.SetBinding(FrameworkElement.WidthProperty,new System.Windows.Data.Binding("ActualWidth"){Source=results,Converter=new RowSpace()});
        SelectResult(b,active);results.Children.Add(b);
    }
    class RowSpace:System.Windows.Data.IValueConverter{
        public object Convert(object v,Type t,object p,System.Globalization.CultureInfo c){return Math.Max(0,(double)v-32);}
        public object ConvertBack(object v,Type t,object p,System.Globalization.CultureInfo c){throw new NotSupportedException();}
    }
    void SetBannerArt(Border target,string path){
        if(String.IsNullOrEmpty(path))return;
        ImageSource art;
        if(artCache.TryGetValue(path,out art)){target.Background=CropArt(art);return;}
        int request=bannerRequest;
        Task.Run(()=>RuneUI.Picture(path,680)).ContinueWith(task=>view.Dispatcher.BeginInvoke(new Action(delegate{
            if(request!=bannerRequest || task.IsFaulted || task.Result==null)return;
            if(artCache.Count==4)artCache.Remove(artOrder.Dequeue());
            artCache[path]=task.Result;artOrder.Enqueue(path);
            target.Background=CropArt(task.Result);
        })));
    }
    static ImageBrush CropArt(ImageSource art){
        return new ImageBrush(art){Viewbox=new Rect(0,.10,1,.372),ViewboxUnits=BrushMappingMode.RelativeToBoundingBox,Stretch=Stretch.Fill};
    }
    FrameworkElement Banner(RuneEntry e,bool hero){
        var deck=new Grid{Height=hero?74:78,ClipToBounds=true};
        if(hero){
            var fade=new LinearGradientBrush{StartPoint=new Point(0,0),EndPoint=new Point(1,0)};
            fade.GradientStops.Add(new GradientStop(Colors.Transparent,0));
            fade.GradientStops.Add(new GradientStop(Color.FromArgb(62,255,255,255),.32));
            fade.GradientStops.Add(new GradientStop(Color.FromArgb(211,255,255,255),.75));
            fade.GradientStops.Add(new GradientStop(Color.FromArgb(80,255,255,255),1));
            var img=new Border{Width=390,HorizontalAlignment=HorizontalAlignment.Right,OpacityMask=fade};
            deck.Children.Add(img);
            SetBannerArt(img,e.SplashPath);
        }
        var line=RuneUI.Row(68,hero?221:320,104,107,110,-1);
        var face=RuneUI.Icon(e,54);face.HorizontalAlignment=HorizontalAlignment.Left;Put(line,face);
        var names=new StackPanel{VerticalAlignment=VerticalAlignment.Center};
        var title=Txt(e.Name,23,White,true);title.ToolTip=e.Name;names.Children.Add(title);
        string sub=hero?e.Title+"   ·   "+String.Join(" / ",e.Roles):e.Tier+"   ·   "+String.Join(" / ",e.Tags);
        var caption=Txt(sub.Trim(' ','·'),12,Muted);caption.ToolTip=caption.Text;names.Children.Add(caption);Put(line,names,1);
        string ink=hero?HeroInk(e):Teal;
        Put(line,Metric(hero?"英雄胜率":"持有胜率",e.Games>0?Percent(e.Wr):"—",ink),2);
        Put(line,Metric(hero?"胜率位次":"持有人次",hero?e.Rank+" / "+data.Heroes.Count:Games(e.Games),hero?ink:White),3);
        if(hero){
            if(data.ValidMatches>0)Put(line,Metric("登场率",Percent((double)e.Games/data.ValidMatches),White),4);
            Put(line,Metric("登场人次",Games(e.Games),White),5);
        }else{
            var desc=Note(e.Description,White,0);desc.LineHeight=18;desc.Height=56;desc.VerticalAlignment=VerticalAlignment.Center;
            desc.ToolTip=e.Description;Grid.SetColumnSpan(desc,2);Put(line,desc,4);
        }
        Put(deck,line);
        return deck;
    }
    static StackPanel Metric(string label,string value,string color){
        var p=new StackPanel{VerticalAlignment=VerticalAlignment.Center};
        p.Children.Add(Txt(label,12,Muted));p.Children.Add(Txt(value,17,color,true,2));return p;
    }
    void ShowHero(RuneEntry hero){
        selectedHero=hero.Id;ClearStage();
        AddRows(stage,74,44,-1);
        Put(stage,Banner(hero,true));Put(stage,strip,0,1);
        var panels=RuneUI.Row(374,1,-1);panels.Margin=new Thickness(0,6,0,0);
        Put(stage,panels,0,2);Put(panels,new Border{Background=RuneUI.Ink(RuneUI.LineColor)},1);
        var compare=Compare(hero,true);compare.Margin=new Thickness(0,0,13,0);Put(panels,compare);
        Put(panels,right,2);right.Children.Add(content);
        var routes=Builds(hero.Id);
        var first=routes.FirstOrDefault(r=>r.Id==routeId)
            ??routes.FirstOrDefault(r=>mine.Any(p=>p.id==r.Id&&p.enabled&&p.isDefault&&!Stale(p)))
            ??routes.FirstOrDefault(r=>!r.Archived&&!r.IsStats&&!IsMine(r))
            ??routes.FirstOrDefault(r=>mine.Any(p=>p.id==r.Id&&p.enabled&&!Stale(p)))
            ??routes.FirstOrDefault(r=>r.IsStats&&!r.Archived)??routes.FirstOrDefault();
        if(first!=null)ShowBuild(first);
        else {content.Children.Add(Note("当前版本没有可用的套路。"));content.Children.Add(addRoute);}
    }
    void ChooseBuild(RuneBuild active){
        var options=Builds(active.HeroId);
        int columns=Math.Min(5,options.Count);
        strip.Children.Clear();strip.Columns=Math.Max(1,columns);
        var shown=options.Take(options.Count>5?4:options.Count).ToList();
        if(shown.Count>0 && !shown.Any(e=>e.Id==active.Id))shown[shown.Count-1]=active;
        foreach(var option in shown){
            bool selected=option.Id==active.Id;
            string title=option.Title.Split('（')[0];
            var label=Txt(String.IsNullOrWhiteSpace(title)?option.Title:title,14,selected?White:Gold,selected);
            label.MaxWidth=890.0/columns-54;
            var tab=Option("",selected,()=>{if(!selected)ShowBuild(option);},"Route"+strip.Children.Count);
            var tabContent=RuneUI.Line();
            if(option.Core.Length>0){
                var image=RuneUI.Icon(data.Rune(option.Core[0]),23);image.Margin=new Thickness(0,0,7,0);tabContent.Children.Add(image);
            }
            tabContent.Children.Add(label);
            tab.Content=tabContent;tab.ToolTip=option.Title+"   ·   "+Origin(option);tab.Height=40;
            strip.Children.Add(tab);
        }
        if(options.Count>5){
            var list=new StackPanel{Width=312};
            var menu=new Popup{Placement=PlacementMode.Bottom,StaysOpen=false,
                Child=new Border{Background=RuneUI.Ink("#010A13"),BorderBrush=RuneUI.Ink("#785A28"),BorderThickness=new Thickness(1),
                    Child=new ScrollViewer{Content=list,MaxHeight=288,VerticalScrollBarVisibility=ScrollBarVisibility.Auto}}};
            foreach(var plan in options){
                var row=Link(plan.Title,delegate{menu.IsOpen=false;ShowBuild(plan);},plan.Id==active.Id);
                row.ToolTip=Origin(plan);list.Children.Add(row);
            }
            var more=Link("全部 "+options.Count+" 套",()=>menu.IsOpen=true,false,"AllRoutes");
            menu.PlacementTarget=more;menu.Child.SetValue(TextBlock.FontFamilyProperty,view.GetValue(TextBlock.FontFamilyProperty));
            strip.Children.Add(more);
        }
    }
    void ShowBuild(RuneBuild r){
        routeId=r.Id;selectedHero=r.HeroId;
        var owner=addRoute.Parent as Panel;
        if(owner!=null)owner.Children.Remove(addRoute);
        content.Children.Clear();ChooseBuild(r);
        var actions=RuneUI.Row(0,-1,0,0,0);
        Put(actions,addRoute,4);
        var title=Txt(r.Title,15,White,true);title.MaxWidth=295;title.ToolTip=r.Title;Put(actions,title);
        var source=Txt("   "+Origin(r),12,Muted);source.ToolTip=Origin(r);Put(actions,source,1);
        if(!r.Archived)Put(actions,B("复制",()=>BeginEdit(r,true),"CopyRoute",false,true),2);
        if(IsMine(r))Put(actions,B("编辑",()=>BeginEdit(r,false),"EditRoute",false,true),3);
        content.Children.Add(actions);
        if(r.IsStats)source.Text="   统计推荐";
        if(!String.IsNullOrWhiteSpace(r.Credit)&&!IsMine(r)&&!r.Archived)source.Text="   "+r.Credit;
        string how=r.How;
        if(r.Archived)content.Children.Add(Note(r.Warning,"#E4AE9B",1));
        if(!String.IsNullOrWhiteSpace(how)){
            var text=Note(String.Join(" ",how.Split((char[])null,StringSplitOptions.RemoveEmptyEntries)),White,1);
            text.LineHeight=how.Length>70?16:18;text.ToolTip=how;content.Children.Add(text);
        }
        RuneGroup(r.HeroId,r.Core,"核心符文",true);RuneGroup(r.HeroId,r.Backup,"备选符文",false);
        if(r.Items.Length+r.Alternatives.Length>0) {
            var sets=RuneUI.Row(-1,-1);
            bool inline=!String.IsNullOrEmpty(how)&&how.Length>68;
            Put(sets,Equipment("出装顺序",r.Items,inline));Put(sets,Equipment("备选装备",r.Alternatives,inline),1);
            content.Children.Add(sets);
        }
    }
    void RuneGroup(int hero,int[] ids,string name,bool core) {
        if(ids.Length==0)return;
        content.Children.Add(Txt(name,14,Gold,true,3));
        var row=new UniformGrid{Columns=4};
        foreach(int id in ids){
            var e=data.Rune(id); var pair=data.Pair(hero,id);
            var cell=RuneUI.Row(35,-1);cell.Margin=new Thickness(0,2,1,0);
            var icon=RuneUI.Icon(e,core?31:28);icon.HorizontalAlignment=HorizontalAlignment.Left;Put(cell,icon);
            var col=new StackPanel();col.Children.Add(Txt(e==null?"已下架":e.Name,13,White,true));
            col.Children.Add(Txt(pair==null?"—":Percent(pair.Wr)+(pair.Low?" !":""),12,pair==null||pair.Low?Muted:Teal,true));
            Put(cell,col,1);
            var action=B(cell,()=>{if(e!=null && data.Runes.ContainsKey(id))Jump(e,true);},"",false,true);
            cell.Width=122; action.Padding=new Thickness(0); action.HorizontalAlignment=HorizontalAlignment.Left;
            action.ToolTip=(e==null?"":e.Name)+(pair==null?"":"   ·   "+pair.Games.ToString("N0")+" 人次");
            row.Children.Add(action);
        }
        content.Children.Add(row);
    }
    StackPanel Equipment(string title,int[] ids,bool inline) {
        var p=new StackPanel();if(ids.Length==0)return p;
        if(inline)p.Orientation=Orientation.Horizontal;
        var header=Txt(inline?(title=="出装顺序"?"成装":"备装"):title,14,Gold,true,4);
        header.Margin=new Thickness(0,4,6,0);
        p.Children.Add(header);
        var line=RuneUI.Line();line.Margin=new Thickness(0,4,0,0);
        foreach(int id in ids){
            RuneEntry item;data.Items.TryGetValue(id,out item);
            var box=RuneUI.Icon(item,inline?30:33);box.Margin=new Thickness(0,0,inline?5:6,0);line.Children.Add(box);
        }
        p.Children.Add(line);return p;
    }
    void ShowRune(RuneEntry rune){
        selectedRune=rune.Id;ClearStage();
        AddRows(stage,78,-1);
        Put(stage,Banner(rune,false));
        var board=RuneUI.Row(-1,1,232);
        Put(stage,board,0,1);
        var list=Compare(rune,false);list.Margin=new Thickness(0,0,16,0);Put(board,list);
        Put(board,new Border{Background=RuneUI.Ink(RuneUI.LineColor)},1);
        var notes=new StackPanel{Margin=new Thickness(15,5,0,0)};
        var eligible=data.Heroes.Values.Select(h=>new {h,p=data.Pair(h.Id,rune.Id)}).Where(x=>x.p!=null&&!x.p.Low&&x.h.Games>0).ToList();
        for(int k=0;k<3;k++){
            var label=Txt(k==0?"最常选":k==1?"高于英雄平均":"低于英雄平均",14,Gold,true,5);
            label.ToolTip=k==0?"按该英雄的持有率排序":"按与该英雄整体胜率的差值排序，单位为百分点";
            notes.Children.Add(label);
            var order=k==0?eligible.OrderByDescending(x=>(double)x.p.Games/x.h.Games):
                k==1?eligible.Where(x=>x.p.Wr>x.h.Wr).OrderByDescending(x=>x.p.Wr-x.h.Wr):
                eligible.Where(x=>x.p.Wr<x.h.Wr).OrderBy(x=>x.p.Wr-x.h.Wr);
            var cells=new UniformGrid{Columns=4,Rows=1,Margin=new Thickness(0,4,0,3)};
            foreach(var x in order.Take(4)){
                var hero=x.h;
                var item=new StackPanel{Width=52};
                item.Children.Add(RuneUI.Icon(hero,29));
                var shortName=Txt(hero.Name,12);shortName.TextAlignment=TextAlignment.Center;item.Children.Add(shortName);
                var metric=Txt(k==0?Percent((double)x.p.Games/hero.Games):((x.p.Wr-hero.Wr)*100).ToString("+0.0;-0.0;0.0")+" pt",12,k==0?White:k==1?Teal:"#FA9494",true);
                metric.TextAlignment=TextAlignment.Center;item.Children.Add(metric);
                var b=B(item,()=>Jump(hero,false),"",false,true);b.ToolTip=GapHint(hero,x.p);b.Padding=new Thickness(0);
                cells.Children.Add(b);
            }
            if(cells.Children.Count>0)notes.Children.Add(cells);else notes.Children.Add(Note("暂无符合条件的记录"));
        }
        Put(board,notes,2);
    }
    static string GapHint(RuneEntry hero,RunePair pair){
        double gap=(pair.Wr-hero.Wr)*100;
        var calculation="持有胜率 "+Percent(pair.Wr)+" − "+hero.Name+"整体胜率 "+Percent(hero.Wr);
        var rounded=Math.Round(pair.Wr*100,1)-Math.Round(hero.Wr*100,1);
        return calculation+(Math.Abs(rounded-Math.Round(gap,1))<.001?" = ":" ≈ ")+
            gap.ToString("+0.0;-0.0;0.0")+" 个百分点";
    }
    sealed class PairItem {
        internal RuneEntry entry,hero;
        internal RunePair pair;
    }
    sealed class PairRow {
        internal readonly Button Button;
        internal readonly Border Rule=RuneUI.Rule(1,1);
        readonly Border face=RuneUI.Icon(null,25);
        readonly Image icon=new Image{Stretch=Stretch.UniformToFill};
        readonly TextBlock name=Txt("",13,White,true),held=Txt("",13,Muted),
            rate=Txt("",13,White,true),gap=Txt("",12,Muted,true),games;
        readonly bool byHero;
        PairItem current;
        internal PairRow(RuneLibrary owner,bool byHero,double[] widths){
            this.byHero=byHero;
            var g=RuneUI.Row(widths);
            var label=RuneUI.Row(32,-1);
            face.HorizontalAlignment=HorizontalAlignment.Left;
            face.BorderBrush=RuneUI.Ink("#785A28");face.Child=icon;
            Put(label,face);Put(label,name,1);Put(g,label);
            Put(g,held,1);Put(g,rate,2);Put(g,gap,3);
            if(!byHero){games=Txt("",13,Muted);Put(g,games,4);}
            foreach(var cell in g.Children.OfType<TextBlock>())cell.TextAlignment=TextAlignment.Right;
            Button=owner.B(g,()=>owner.Jump(current.entry,byHero),"",false,true);
            Button.HorizontalAlignment=HorizontalAlignment.Left;
            Button.Padding=new Thickness(1);Button.Height=PairViewport.Height-3;
            Rule.Width=widths.Sum()+2;
        }
        internal void Bind(PairItem item,int index){
            double top=index*PairViewport.Height;
            if(Canvas.GetTop(Button)!=top){
                Canvas.SetTop(Button,top);Canvas.SetTop(Rule,top+PairViewport.Height-3);
            }
            if(current==item)return;
            current=item;
            var e=item.entry;var pair=item.pair;
            e.BindIcon(icon);
            face.ToolTip=e.Name+(String.IsNullOrEmpty(e.Description)?"":"\n"+e.Description);
            name.Text=e.Name;
            double delta=pair==null?0:(pair.Wr-item.hero.Wr)*100;
            held.Text=pair==null||item.hero.Games==0?"—":Percent((double)pair.Games/item.hero.Games);
            rate.Text=pair==null?"—":Percent(pair.Wr)+(pair.Low?" !":"");
            rate.Foreground=RuneUI.Ink(pair==null?Muted:White);
            gap.Text=pair==null?"—":delta.ToString("+0.0;-0.0;0.0")+" pt";
            gap.Foreground=RuneUI.Ink(pair==null||pair.Low?Muted:delta>0?Teal:delta<0?"#FA9494":White);
            if(!byHero)games.Text=pair==null?"—":pair.Games.ToString("N0");
            Button.ToolTip=e.Name+"    "+(byHero?e.Tier:String.Join(" / ",e.Roles))+(pair==null?"    无记录":"    "+pair.Games.ToString("N0")+" 人次\n"+GapHint(item.hero,pair))+(byHero?"\n"+e.Description:"");
        }
    }
    // One viewport per column layout. Reuse the same control tree on a new
    // detail page, and only move rows that cross a viewport edge on scroll.
    sealed class PairViewport {
        internal const int Height=35;
        internal readonly ScrollViewer Scroll;
        readonly RuneLibrary owner;
        readonly bool byHero;
        readonly double[] widths;
        readonly Canvas rows;
        readonly List<PairRow> visible=new List<PairRow>();
        readonly Stack<PairRow> spare=new Stack<PairRow>();
        readonly TextBlock empty=Note("没有匹配的结果");
        List<PairItem> sorted=new List<PairItem>();
        int start;
        internal PairViewport(RuneLibrary owner,bool byHero,double[] widths){
            this.owner=owner;this.byHero=byHero;this.widths=widths;
            rows=new Canvas{Width=widths.Sum()+2,HorizontalAlignment=HorizontalAlignment.Left};
            Scroll=new ScrollViewer{Name="PairResults",Content=rows,HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled,VerticalScrollBarVisibility=ScrollBarVisibility.Auto};
            Scroll.ScrollChanged+=delegate{Fill(Scroll.VerticalOffset);};
        }
        internal void Display(List<PairItem> matches){
            sorted=matches;
            rows.Tag=sorted.Count;
            rows.Height=Math.Max(1,sorted.Count)*Height;
            if(Scroll.VerticalOffset!=0)Scroll.ScrollToTop();
            if(empty.Parent==rows)rows.Children.Remove(empty);
            start=-1;
            Fill(0);
            if(sorted.Count==0)rows.Children.Add(empty);
        }
        void Release(int index){
            spare.Push(visible[index]);visible.RemoveAt(index);
            rows.Children.RemoveRange(index*2,2);
        }
        void Insert(int index){
            var row=spare.Count==0?new PairRow(owner,byHero,widths):spare.Pop();
            visible.Insert(index,row);
            rows.Children.Insert(index*2,row.Button);
            rows.Children.Insert(index*2+1,row.Rule);
        }
        void Fill(double offset){
            int first=Math.Min(sorted.Count,Math.Max(0,(int)(offset/Height)-2));
            int count=Math.Min(sorted.Count-first,(int)Math.Ceiling((Scroll.ViewportHeight>0?Scroll.ViewportHeight:330)/Height)+5);
            if(start==first && visible.Count==count)return;
            // Preserve both canvas child order and keyboard traversal order.
            if(start>=0 && first<start+visible.Count && start<first+count){
                while(start+visible.Count>first+count)Release(visible.Count-1);
                while(start<first){Release(0);start++;}
                while(start>first){Insert(0);start--;}
            }
            while(visible.Count>count)Release(visible.Count-1);
            while(visible.Count<count)Insert(visible.Count);
            start=first;
            for(int i=0;i<count;i++)visible[i].Bind(sorted[first+i],first+i);
        }
    }
    PairViewport heroPairs,runePairs;
    DockPanel Compare(RuneEntry focus,bool byHero){
        legend.Text=RateGap+sampleLegend;
        var all=(byHero?data.Runes:data.Heroes).Values.Select(e=>new PairItem{
            entry=e,hero=byHero?focus:e,pair=byHero?data.Pair(focus.Id,e.Id):data.Pair(e.Id,focus.Id)
        }).ToList();
        var panel=new DockPanel();
        var topLine=RuneUI.Row(-1,byHero?138:175);
        var pick=RuneUI.Line();Put(topLine,pick);
        var search=RuneUI.Field(45,byHero?"查找符文":"查找英雄");search.Name="PairSearch";
        var hint=Txt(byHero?"查符文或机制":"查英雄或称号",12,Muted);
        Put(topLine,SearchBox(search,hint,"ClearPair"),1);
        DockPanel.SetDock(topLine,Dock.Top);panel.Children.Add(topLine);
        double[] widths=byHero?new double[]{138,56,72,68}:new double[]{195,93,98,104,108};
        var head=RuneUI.Row(widths);head.Margin=new Thickness(1,0,0,0);
        DockPanel.SetDock(head,Dock.Top);panel.Children.Add(head);
        var viewport=byHero?(heroPairs??(heroPairs=new PairViewport(this,true,widths))):
                            (runePairs??(runePairs=new PairViewport(this,false,widths)));
        var previous=viewport.Scroll.Parent as Panel;
        if(previous!=null)previous.Children.Remove(viewport.Scroll);
        panel.Children.Add(viewport.Scroll);
        int order=2;bool desc=true;
        Action render=delegate{
            string q=search.Text.Trim();hint.Visibility=q==""?Visibility.Visible:Visibility.Collapsed;
            var matches=all.Where(x=>byHero?(pairTier==0||x.entry.Tier==tiers[pairTier])&&MatchRune(x.entry,q):
                (reverseRole==0||x.entry.Roles.Contains(roles[reverseRole]))&&MatchHero(x.entry,q));
            viewport.Display(matches.OrderBy(x=>x.pair==null?2:x.pair.Low?1:0)
                .ThenBy(x=>x.pair==null?0:(desc?-1:1)*(order==1?(double)x.pair.Games/Math.Max(1,x.hero.Games):order==2?x.pair.Wr:order==3?x.pair.Wr-x.hero.Wr:x.pair.Games)).ToList());
        };
        Action refreshFilter=null;
        refreshFilter=delegate{
            Segments(pick,byHero?tiers:roles,byHero?pairTier:reverseRole,"PairFilter",delegate(int n){
                if(n==(byHero?pairTier:reverseRole))return;
                if(byHero)pairTier=n;else reverseRole=n;refreshFilter();render();
            });
        };
        var names=new[]{byHero?"符文":"英雄","持有率","持有胜率","胜率差","持有人次"};
        var headers=new TextBlock[widths.Length];
        Action refreshHeaders=delegate{
            for(int i=1;i<headers.Length;i++){
                headers[i].Text=names[i]+(order==i?(desc?" ↓":" ↑"):"");
                headers[i].Foreground=RuneUI.Ink(order==i?Gold:Muted);
            }
        };
        Put(head,Txt(names[0],12,Muted));
        for(int i=1;i<widths.Length;i++){
            int j=i;
            headers[i]=Txt("",12,Muted);
            var button=B(headers[i],delegate{desc=order!=j||!desc;order=j;refreshHeaders();render();},"Order"+i,false,true);
            button.HorizontalAlignment=HorizontalAlignment.Right;button.Padding=new Thickness(1);
            button.ToolTip=i==1?"该英雄持有此符文的人次占比":i==2?"持有该符文时的胜率":i==3?RateGap:"持有该符文的人次";
            Put(head,button,i);
        }
        search.TextChanged+=delegate{render();};refreshFilter();refreshHeaders();render();
        return panel;
    }
}
