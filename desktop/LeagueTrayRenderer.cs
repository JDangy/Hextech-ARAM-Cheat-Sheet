using System;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Shapes;
using System.Windows.Threading;
using Drawing=System.Drawing;

// One WPF ContextMenu owns both popup geometry and real MenuItem interaction.
// No ToolStripControlHost, ElementHost, bitmap, fixed WinForms viewport or scroller.
internal sealed class LeagueTrayMenu : IDisposable {
    internal readonly ContextMenu View;
    internal readonly MenuItem PauseAction,OpenAction,ExitAction;
    readonly TextBlock status;
    readonly Ellipse dot;
    TrayPopupAnchor anchor;
    HwndSource popupSource;
    internal LeagueTrayMenu(Action open,Func<Task> pause,Action exit) {
        using(var stream=Assembly.GetExecutingAssembly().GetManifestResourceStream("Rune.tray.xaml")) {
            if(stream==null)throw new InvalidOperationException("托盘界面资源缺失。");
            View=(ContextMenu)XamlReader.Load(stream);
        }
        View.FontFamily=LeagueSkin.UiFamily();
        PauseAction=(MenuItem)View.FindName("PauseAction");OpenAction=(MenuItem)View.FindName("OpenAction");ExitAction=(MenuItem)View.FindName("ExitAction");
        status=(TextBlock)View.FindName("StatusText");dot=(Ellipse)View.FindName("StatusDot");
        if(status==null||dot==null)throw new InvalidOperationException("托盘状态控件缺失。");
        PauseAction.Click+=async delegate { if(!PauseAction.IsEnabled)return;Close();await pause(); };
        OpenAction.Click+=delegate {Close();open();};ExitAction.Click+=delegate {Close();exit();};
        View.PreviewKeyDown+=delegate(object sender,System.Windows.Input.KeyEventArgs e) {
            if(e.Key==System.Windows.Input.Key.Escape){Close();e.Handled=true;}
        };
        View.Opened+=delegate {
            popupSource=PresentationSource.FromVisual(View) as HwndSource;
            if(popupSource!=null)popupSource.AddHook(PopupMessages);
            FitAndPosition();
            View.Dispatcher.BeginInvoke(DispatcherPriority.ContextIdle,new Action(FitAndPosition));
        };
        View.Closed+=delegate {DetachSource();};
    }
    IntPtr PopupMessages(IntPtr hwnd,int message,IntPtr wparam,IntPtr lparam,ref bool handled) {
        if(message==0x02E0&&View.IsOpen)
            View.Dispatcher.BeginInvoke(DispatcherPriority.ContextIdle,new Action(FitAndPosition));
        return IntPtr.Zero;
    }
    void DetachSource() {
        if(popupSource!=null&&!popupSource.IsDisposed)popupSource.RemoveHook(PopupMessages);
        popupSource=null;
    }
    internal void SetState(string text,bool paused,bool canPause,bool ready) {
        status.Text=text;PauseAction.IsChecked=paused;PauseAction.IsEnabled=canPause;
        dot.Fill=new SolidColorBrush((Color)ColorConverter.ConvertFromString(paused?"#C89B3C":ready?"#0AC8B9":"#C8AA6E"));
    }
    internal bool IsPaused {get{return PauseAction.IsChecked;}}
    void FitAndPosition() {
        if(!View.IsOpen||anchor==null||popupSource==null||popupSource.IsDisposed)return;
        double renderDpi=popupSource.CompositionTarget.TransformToDevice.M11;
        double factor=anchor.Scale/Math.Max(.5,renderDpi);
        var transform=View.LayoutTransform as ScaleTransform;
        if(transform==null||Math.Abs(transform.ScaleX-factor)>.0001)
            View.LayoutTransform=new ScaleTransform(factor,factor);
        View.UpdateLayout();
        using(new TrayNative.PhysicalCoordinates()) {
            TrayNative.Rect bounds;
            if(!TrayNative.GetWindowRect(popupSource.Handle,out bounds))return;
            var location=anchor.Place(new Drawing.Size(bounds.right-bounds.left,bounds.bottom-bounds.top));
            TrayNative.SetWindowPos(popupSource.Handle,IntPtr.Zero,location.X,location.Y,0,0,0x0015);
        }
    }
    internal void OpenFromTray(TrayPopupAnchor placement) {
        if(View.IsOpen)Close();
        anchor=placement;
        // Menu size follows the tray monitor's DPI. It does not depend on
        // the hidden main window or its current dimensions.
        View.PlacementTarget=null;View.Placement=PlacementMode.AbsolutePoint;
        var predicted=anchor.Place(new Drawing.Size((int)Math.Ceiling(View.Width*anchor.Scale),(int)Math.Ceiling(View.Height*anchor.Scale)));
        double renderDpi=TrayNative.SystemScale();
        View.LayoutTransform=new ScaleTransform(anchor.Scale/renderDpi,anchor.Scale/renderDpi);
        View.HorizontalOffset=predicted.X/renderDpi;View.VerticalOffset=predicted.Y/renderDpi;
        View.IsOpen=true;
    }
    // Opens the actual popup on the caller's desktop. QA uses a separate,
    // never-switched Windows desktop and absolute placement, not a fake view.
    internal void OpenAtForTest(double x,double y,double dpiScale) {
        var screen=System.Windows.Forms.Screen.FromPoint(new Drawing.Point((int)x,(int)y));
        OpenFromTray(new TrayPopupAnchor(new Drawing.Rectangle((int)x,(int)y,24,24),Drawing.Rectangle.Empty,screen.WorkingArea,dpiScale));
    }
    internal void Close(){View.IsOpen=false;}
    public void Dispose(){Close();DetachSource();}
}
