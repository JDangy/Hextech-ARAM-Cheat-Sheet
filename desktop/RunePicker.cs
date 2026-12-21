using System;
using System.Collections.Generic;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

// A picker lives for one data revision. Only the viewport plus one row on each
// side has visual elements. Recycling never changes which entry a click opens.
internal sealed partial class RuneLibrary {
    Picker heroPicker, runePicker;

    void OpenPicker(){
        if(edit!=null)return;
        picking=true;
        Filters();
        var picker=mode==0 ? (heroPicker ?? (heroPicker=new Picker(this,true)))
                          : (runePicker ?? (runePicker=new Picker(this,false)));
        if(picker.Root.Parent!=stage){
            ClearStage();
            Put(stage,picker.Root);
        }
        picker.Refresh();
    }

    sealed class Picker {
        internal readonly DockPanel Root=new DockPanel();
        readonly RuneLibrary owner;
        readonly bool heroes;
        readonly int columns,height;
        readonly TextBlock title=Txt("",16,White,true);
        readonly StackPanel sorts=RuneUI.Line();
        readonly WrapPanel groups=new WrapPanel{Margin=new Thickness(0,3,0,6)};
        readonly ScrollViewer scroll=new ScrollViewer{VerticalScrollBarVisibility=ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled,HorizontalContentAlignment=HorizontalAlignment.Stretch};
        readonly Canvas grid=new Canvas{Name="PickerList",VerticalAlignment=VerticalAlignment.Top};
        readonly StackPanel empty=new StackPanel{VerticalAlignment=VerticalAlignment.Center,HorizontalAlignment=HorizontalAlignment.Center};
        readonly List<Card> cells=new List<Card>();
        readonly Dictionary<string,RuneEntry[]> orders=new Dictionary<string,RuneEntry[]>();
        readonly string[] sortNames;
        List<RuneEntry> matches=new List<RuneEntry>();
        int firstRow=-1;
        double lastWidth;

        internal Picker(RuneLibrary library,bool hero){
            owner=library;heroes=hero;columns=heroes?4:3;height=heroes?67:127;
            var head=RuneUI.Row(-1,0);
            Put(head,title);Put(head,sorts,1);
            sortNames=new[]{heroes?"登场率":"持有人次","胜率","名称"};
            foreach(string name in sortNames){
                sorts.Children.Add(owner.Option(name,false,delegate{
                    if((heroes?owner.heroSort:owner.runeSort)==name)return;
                    if(heroes)owner.heroSort=name;else owner.runeSort=name;
                    Refresh();
                },"Sort"+sorts.Children.Count));
            }
            DockPanel.SetDock(head,Dock.Top);Root.Children.Add(head);
            if(!heroes && owner.tags.Length!=0){
                foreach(string item in new[]{""}.Concat(owner.tags)){
                    var b=owner.Option(item.Length==0?"全部机制":item,false,delegate{
                        if(owner.tag!=item){owner.tag=item;Refresh();}
                    },"Tag"+groups.Children.Count,12);
                    b.MinHeight=25;groups.Children.Add(b);
                }
                DockPanel.SetDock(groups,Dock.Top);Root.Children.Add(groups);
            }
            var rule=RuneUI.Rule(4,6);
            DockPanel.SetDock(rule,Dock.Top);Root.Children.Add(rule);
            empty.Children.Add(Txt(heroes?"没有匹配的英雄":"没有匹配的符文",18,White,true));
            var reset=owner.B("清空筛选",delegate{
                owner.ClearFind();owner.role=owner.grade=0;owner.tag="";owner.OpenPicker();
            });
            reset.Margin=new Thickness(0,14,0,0);empty.Children.Add(reset);
            var body=new Grid();
            Root.Children.Add(body);body.Children.Add(empty);body.Children.Add(scroll);
            scroll.Content=grid;
            scroll.ScrollChanged+=delegate{Fill(scroll.VerticalOffset);};
            grid.SizeChanged+=delegate{Fill(scroll.VerticalOffset);};
        }
        RuneEntry[] Ordered(string sort){
            RuneEntry[] order;
            if(!orders.TryGetValue(sort,out order)){
                var items=(heroes?owner.data.Heroes:owner.data.Runes).Values;
                order=(sort=="名称"?items.OrderBy(e=>e.Name).ThenByDescending(e=>e.Games):
                       sort=="胜率"?items.OrderByDescending(e=>e.Wr):items.OrderByDescending(e=>e.Games)).ToArray();
                orders.Add(sort,order);
            }
            return order;
        }
        internal void Refresh(){
            string sort=heroes?owner.heroSort:owner.runeSort;
            string q=owner.find.Text.Trim();
            var filtered=Ordered(sort).Where(e=>heroes
                ? (owner.role==0||e.Roles.Contains(owner.roles[owner.role])) && (q==""||MatchHero(e,q))
                : (owner.grade==0||e.Tier==owner.tiers[owner.grade]) && (owner.tag==""||e.Tags.Contains(owner.tag)) && (q==""||MatchRune(e,q)));
            if(q!="")filtered=filtered.OrderBy(e=>e.Name.Equals(q,StringComparison.OrdinalIgnoreCase)?0:e.Name.Contains(q)?1:2);
            matches=filtered.ToList();
            owner.firstChoice=matches.FirstOrDefault();
            title.Text=(heroes?(owner.role==0?"全部英雄":owner.roles[owner.role]):
                (owner.grade==0?"全部符文":owner.tiers[owner.grade]+"符文"))+"   "+matches.Count;
            for(int i=0;i<sorts.Children.Count;i++)SetOption((Button)sorts.Children[i],sort==sortNames[i]);
            for(int i=0;i<groups.Children.Count;i++)SetOption((Button)groups.Children[i],owner.tag==(i==0?"":owner.tags[i-1]));
            empty.Visibility=matches.Count==0?Visibility.Visible:Visibility.Collapsed;
            scroll.Visibility=matches.Count==0?Visibility.Collapsed:Visibility.Visible;
            grid.Tag=matches.Count;
            grid.Height=((matches.Count+columns-1)/columns)*height;
            if(scroll.VerticalOffset!=0)scroll.ScrollToTop();
            firstRow=-1;Fill(0);
        }
        void Fill(double offset){
            int first=Math.Max(0,(int)(offset/height)-1);
            double width=grid.ActualWidth>0?grid.ActualWidth:Math.Max(1,owner.view.ActualWidth-9);
            int rows=(int)Math.Ceiling((scroll.ViewportHeight>0?scroll.ViewportHeight:465)/height)+2;
            int count=Math.Min(rows*columns,matches.Count);
            if(firstRow==first && lastWidth==width && cells.Count>=count && visibleCount==count)return;
            visibleCount=count;firstRow=first;lastWidth=width;
            while(cells.Count<count){
                var card=new Card(owner,heroes);
                cells.Add(card);grid.Children.Add(card.Button);
            }
            // Ring of rows keeps the unchanged cards in place during scrolling.
            int start=first*columns;
            int ringOffset=count==0?0:start%count;
            int selected=heroes?owner.selectedHero:owner.selectedRune;
            for(int slot=0;slot<cells.Count;slot++){
                var card=cells[slot];
                int index=slot<count ? start+(slot>=ringOffset?slot-ringOffset:slot+count-ringOffset) : matches.Count;
                if(index>=matches.Count){
                    if(card.Button.Visibility!=Visibility.Collapsed){card.Button.Visibility=Visibility.Collapsed;card.Button.Name="";}
                    continue;
                }
                var b=card.Button;
                b.Visibility=Visibility.Visible;
                var entry=matches[index];
                card.Bind(entry,entry.Id==selected);
                double left=Math.Round(width*(index%columns)/columns);
                double w=Math.Round(width*(index%columns+1)/columns)-left;
                if(b.Width!=w-6)b.Width=Math.Max(0,w-6);
                if(Canvas.GetLeft(b)!=left)Canvas.SetLeft(b,left);
                double top=(index/columns)*height;
                if(Canvas.GetTop(b)!=top)Canvas.SetTop(b,top);
                if(b.TabIndex!=index)b.TabIndex=index;
            }
        }
        int visibleCount;
    }

    sealed class Card {
        internal readonly Button Button;
        readonly RuneLibrary owner;
        readonly bool hero;
        readonly Border icon;
        readonly TextBlock name=Txt("",14,White,true), sub=Txt("",12,Muted), rate;
        readonly TextBlock description, noSample;
        readonly Border[] faces;
        RuneEntry current;
        bool selected;

        internal Card(RuneLibrary library,bool isHero){
            owner=library;hero=isHero;
            var block=new StackPanel{Width=hero?200:263};
            var line=RuneUI.Row(hero?46:44,-1,0);
            icon=Frame(hero?38:34);Put(line,icon);
            var names=new StackPanel{VerticalAlignment=VerticalAlignment.Center};
            names.Children.Add(name);names.Children.Add(sub);Put(line,names,1);
            rate=Txt("",hero?13:15,Teal,true);rate.Margin=new Thickness(4,0,0,0);
            Put(line,rate,2);block.Children.Add(line);
            if(!hero){
                description=Note("",White,5);description.LineHeight=17;description.Height=34;
                block.Children.Add(description);
                var row=RuneUI.Line();row.Margin=new Thickness(0,5,0,0);row.Children.Add(Txt("常选英雄  ",12,Muted));
                faces=new Border[5];
                for(int i=0;i<faces.Length;i++){
                    faces[i]=Frame(24);faces[i].Margin=new Thickness(0,0,7,0);row.Children.Add(faces[i]);
                }
                noSample=Txt("样本不足",12,Muted);row.Children.Add(noSample);block.Children.Add(row);
            }
            Button=owner.B(block,()=>owner.SelectEntry(current),"",false,true);
            Button.BorderThickness=new Thickness(0,0,0,1);
            Button.Margin=new Thickness(1,1,5,1);Button.Height=hero?65:125;
        }
        static Border Frame(int size){
            var frame=RuneUI.Icon(null,size);frame.BorderBrush=RuneUI.Ink("#785A28");
            frame.HorizontalAlignment=HorizontalAlignment.Left;
            frame.Child=new Image{Stretch=Stretch.UniformToFill};return frame;
        }
        static void SetIcon(Border frame,RuneEntry entry){
            entry.BindIcon((Image)frame.Child);
            frame.ToolTip=entry.Name+(entry.Description==""?"":"\n"+entry.Description);
        }
        internal void Bind(RuneEntry e,bool active){
            if(Button.Name.Length==0 || current!=e)Button.Name="PickerChoice"+e.Id;
            if(current==e && selected==active)return;
            if(current==null || selected!=active){
                selected=active;
                name.Foreground=RuneUI.Ink(active?Gold:White);
                Button.BorderBrush=RuneUI.Ink(active?Gold:RuneUI.LineColor);
                Button.Background=RuneUI.Ink(active?"#1AC8AA6E":"#00000000");
            }
            if(current==e)return;
            current=e;
            SetIcon(icon,e);name.Text=e.Name;rate.Text=Percent(e.Wr);
            if(hero){
                sub.Text="登场 "+(owner.data.ValidMatches>0?Percent((double)e.Games/owner.data.ValidMatches):Games(e.Games));
                rate.Foreground=RuneUI.Ink(owner.HeroInk(e));
            }else{
                sub.Text=e.Tier+"  ·  "+Games(e.Games)+" 人次";
                description.Text=e.Description;
                for(int i=0;i<faces.Length;i++){
                    faces[i].Visibility=i<e.PopularHeroes.Length?Visibility.Visible:Visibility.Collapsed;
                    if(i<e.PopularHeroes.Length)SetIcon(faces[i],e.PopularHeroes[i]);
                }
                noSample.Visibility=e.PopularHeroes.Length==0?Visibility.Visible:Visibility.Collapsed;
            }
            Button.ToolTip=e.Name+"  "+(hero?e.Title+"   "+String.Join(" / ",e.Roles)+"\n胜率第 "+e.Rank+" 名    登场 "+Games(e.Games)+" 人次":e.Description);
        }
    }
}
