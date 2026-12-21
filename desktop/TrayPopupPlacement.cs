using System;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using Drawing=System.Drawing;
using Forms=System.Windows.Forms;

// Rectangles are physical screen pixels; Scale is the tray monitor's DPI / 96.
internal sealed class TrayPopupAnchor {
    internal readonly Drawing.Rectangle Icon,Exclusion,WorkArea;
    internal readonly double Scale;
    internal bool Expanded {get{return !Exclusion.IsEmpty;}}
    internal TrayPopupAnchor(Drawing.Rectangle icon,Drawing.Rectangle exclusion,Drawing.Rectangle workArea,double scale) {
        Icon=icon;Exclusion=exclusion;WorkArea=workArea;Scale=Math.Max(.75,Math.Min(6,scale));
    }
    internal Drawing.Point Place(Drawing.Size size) {
        int gap=(int)Math.Ceiling(12*Scale),edge=(int)Math.Ceiling(8*Scale);
        var area=WorkArea;var target=Expanded?Exclusion:Icon;
        var candidates=new List<Drawing.Point>();
        if(Expanded) {
            candidates.Add(new Drawing.Point(target.Left-gap-size.Width,target.Bottom-size.Height));
            candidates.Add(new Drawing.Point(target.Right+gap,target.Bottom-size.Height));
        }
        candidates.Add(new Drawing.Point(target.Right-size.Width,Math.Min(target.Top,area.Bottom)-gap-size.Height));
        candidates.Add(new Drawing.Point(target.Right-size.Width,Math.Max(target.Bottom,area.Top)+gap));
        if(!Expanded) {
            candidates.Add(new Drawing.Point(target.Left-gap-size.Width,target.Bottom-size.Height));
            candidates.Add(new Drawing.Point(target.Right+gap,target.Bottom-size.Height));
        }
        long leastOverlap=Int64.MaxValue;var best=new Drawing.Point(area.Left+edge,area.Top+edge);
        var protectedArea=target;protectedArea.Inflate(gap,gap);
        foreach(var candidate in candidates) {
            int x=Math.Max(area.Left+edge,Math.Min(candidate.X,area.Right-edge-size.Width));
            int y=Math.Max(area.Top+edge,Math.Min(candidate.Y,area.Bottom-edge-size.Height));
            var rect=new Drawing.Rectangle(x,y,size.Width,size.Height);
            var overlap=Drawing.Rectangle.Intersect(rect,protectedArea);
            long pixels=Math.Max(0,overlap.Width)*(long)Math.Max(0,overlap.Height);
            if(pixels==0)return rect.Location;
            if(pixels<leastOverlap){leastOverlap=pixels;best=rect.Location;}
        }
        return best;
    }
    internal static TrayPopupAnchor Capture(Forms.NotifyIcon tray) {
        using(new TrayNative.PhysicalCoordinates()) {
            TrayNative.Point cursor;bool cursorKnown=TrayNative.GetCursorPos(out cursor);
            Drawing.Rectangle icon;
            if(!TryIconRect(tray,out icon)) {
                var point=cursorKnown?new Drawing.Point(cursor.x,cursor.y):new Drawing.Point(Forms.Screen.PrimaryScreen.WorkingArea.Right-24,Forms.Screen.PrimaryScreen.WorkingArea.Bottom);
                icon=new Drawing.Rectangle(point.X-12,point.Y-12,24,24);
            }
            var center=new TrayNative.Point {x=icon.Left+icon.Width/2,y=icon.Top+icon.Height/2};
            var monitor=TrayNative.MonitorFromPoint(center,2);
            var screen=Forms.Screen.FromPoint(new Drawing.Point(center.x,center.y));
            var exclusion=Drawing.Rectangle.Empty;IntPtr dpiWindow=IntPtr.Zero;
            TrayNative.EnumWindows(delegate(IntPtr hwnd,IntPtr unused) {
                if(!TrayNative.IsWindowVisible(hwnd))return true;
                var name=TrayNative.ClassName(hwnd);TrayNative.Rect rect;
                if(!TrayNative.GetWindowRect(hwnd,out rect))return true;
                var window=rect.DrawingRect;
                if((name=="Shell_TrayWnd"||name=="Shell_SecondaryTrayWnd")&&TrayNative.MonitorFromWindow(hwnd,2)==monitor)
                    dpiWindow=hwnd;
                if(IsOverflowClass(name)&&window.IntersectsWith(icon))exclusion=window;
                return true;
            },IntPtr.Zero);
            // Shell window classes can change. Restrict the fallback to a
            // small Explorer-owned root that actually contains our tray icon.
            if(exclusion.IsEmpty) {
                IntPtr root=TrayNative.GetAncestor(TrayNative.WindowFromPoint(center),2);TrayNative.Rect rect;
                if(root!=IntPtr.Zero&&TrayNative.IsWindowVisible(root)&&TrayNative.GetWindowRect(root,out rect)) {
                    var window=rect.DrawingRect;
                    if(window.Width>icon.Width*2&&window.Height>icon.Height*2&&window.Width<screen.Bounds.Width/2&&window.Height<screen.Bounds.Height/2&&window.IntersectsWith(icon)&&TrayNative.IsExplorerWindow(root))
                        exclusion=window;
                }
            }
            return new TrayPopupAnchor(icon,exclusion,screen.WorkingArea,TrayNative.WindowScale(dpiWindow));
        }
    }
    internal static bool IsOverflowClass(string name) {
        return name=="NotifyIconOverflowWindow"||name=="TopLevelWindowForOverflowXamlIsland";
    }
    static bool TryIconRect(Forms.NotifyIcon tray,out Drawing.Rectangle rect) {
        rect=Drawing.Rectangle.Empty;
        try {
            var flags=BindingFlags.Instance|BindingFlags.NonPublic;var type=typeof(Forms.NotifyIcon);
            var id=type.GetField("_id",flags)??type.GetField("id",flags);
            var window=type.GetField("_window",flags)??type.GetField("window",flags);
            if(id==null||window==null)return false;
            var native=window.GetValue(tray) as Forms.NativeWindow;if(native==null||native.Handle==IntPtr.Zero)return false;
            var identifier=new TrayNative.IconIdentifier {size=(uint)Marshal.SizeOf(typeof(TrayNative.IconIdentifier)),window=native.Handle,id=Convert.ToUInt32(id.GetValue(tray))};
            TrayNative.Rect bounds;
            if(TrayNative.Shell_NotifyIconGetRect(ref identifier,out bounds)!=0||bounds.right<=bounds.left||bounds.bottom<=bounds.top)return false;
            rect=bounds.DrawingRect;return true;
        }catch(EntryPointNotFoundException){return false;}
        catch(ArgumentException){return false;}
        catch(MemberAccessException){return false;}
    }
}

internal static class TrayNative {
    [StructLayout(LayoutKind.Sequential)] internal struct Point {internal int x,y;}
    [StructLayout(LayoutKind.Sequential)] internal struct Rect {
        internal int left,top,right,bottom;
        internal Drawing.Rectangle DrawingRect {get{return Drawing.Rectangle.FromLTRB(left,top,right,bottom);}}
    }
    [StructLayout(LayoutKind.Sequential)] internal struct IconIdentifier {internal uint size;internal IntPtr window;internal uint id;internal Guid guid;}
    internal delegate bool WindowCallback(IntPtr hwnd,IntPtr arg);
    [DllImport("shell32.dll")] internal static extern int Shell_NotifyIconGetRect(ref IconIdentifier identifier,out Rect rect);
    [DllImport("user32.dll")] internal static extern bool GetWindowRect(IntPtr hwnd,out Rect rect);
    [DllImport("user32.dll")] internal static extern bool SetWindowPos(IntPtr hwnd,IntPtr insertAfter,int x,int y,int width,int height,uint flags);
    [DllImport("user32.dll")] internal static extern bool GetCursorPos(out Point point);
    [DllImport("user32.dll")] internal static extern bool EnumWindows(WindowCallback callback,IntPtr arg);
    [DllImport("user32.dll")] internal static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetClassName(IntPtr hwnd,StringBuilder value,int length);
    [DllImport("user32.dll")] internal static extern IntPtr WindowFromPoint(Point point);
    [DllImport("user32.dll")] internal static extern IntPtr GetAncestor(IntPtr hwnd,uint flags);
    [DllImport("user32.dll")] internal static extern IntPtr MonitorFromPoint(Point point,uint flags);
    [DllImport("user32.dll")] internal static extern IntPtr MonitorFromWindow(IntPtr hwnd,uint flags);
    [DllImport("user32.dll")] static extern uint GetDpiForWindow(IntPtr hwnd);
    [DllImport("user32.dll")] static extern uint GetDpiForSystem();
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd,out uint pid);
    [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    internal static string ClassName(IntPtr hwnd){var value=new StringBuilder(256);GetClassName(hwnd,value,value.Capacity);return value.ToString();}
    internal static bool IsExplorerWindow(IntPtr hwnd) {
        uint pid;GetWindowThreadProcessId(hwnd,out pid);
        try{using(var process=System.Diagnostics.Process.GetProcessById((int)pid))return String.Equals(process.ProcessName,"explorer",StringComparison.OrdinalIgnoreCase);}
        catch(ArgumentException){return false;}
        catch(System.ComponentModel.Win32Exception){return false;}
        catch(InvalidOperationException){return false;}
    }
    internal static double WindowScale(IntPtr hwnd) {
        try{uint dpi=hwnd!=IntPtr.Zero?GetDpiForWindow(hwnd):0;if(dpi>=72)return dpi/96.0;}
        catch(EntryPointNotFoundException){}
        return SystemScale();
    }
    internal static double SystemScale() {
        try{uint dpi=GetDpiForSystem();if(dpi>=72)return dpi/96.0;}
        catch(EntryPointNotFoundException){}
        using(var graphics=Drawing.Graphics.FromHwnd(IntPtr.Zero))return graphics.DpiX/96.0;
    }
    internal sealed class PhysicalCoordinates:IDisposable {
        readonly IntPtr previous;
        internal PhysicalCoordinates(){try{previous=SetThreadDpiAwarenessContext(new IntPtr(-4));}catch(EntryPointNotFoundException){}}
        public void Dispose(){if(previous!=IntPtr.Zero)SetThreadDpiAwarenessContext(previous);}
    }
}
