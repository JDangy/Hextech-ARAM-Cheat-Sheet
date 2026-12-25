using System;
using System.Drawing;
using System.IO;
using System.Windows.Forms;

// The notification belongs to this desktop, never to the game window.
internal sealed class StartupNotification : Form {
    internal const string AppName = "海克斯助手";
    internal const string ClosingText = "检测到联盟客户端关闭，海克斯助手即将自动关闭";
    internal const int DisplayMs = 3200;
    internal const int ReleaseDisplayMs = 8000;
    static StartupNotification current;
    internal static bool IsShowing { get { return current != null; } }
    readonly Action openRelease;
    readonly Timer timer = new Timer { Interval = DisplayMs };
    readonly string heading, message;
    readonly Image icon;
    readonly float scale;
    readonly Font titleFont, bodyFont;

    protected override bool ShowWithoutActivation { get { return true; } }
    protected override CreateParams CreateParams {
        get {
            var p = base.CreateParams;
            p.ExStyle |= 0x08000000 | 0x80; // WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            return p;
        }
    }
    internal StartupNotification(bool ending, bool automatic, string logo, Rectangle area, float dpi)
        : this(ending, automatic, logo, area, dpi, null, null) { }
    internal StartupNotification(bool ending, bool automatic, string logo, Rectangle area, float dpi,
                                 Version available, Action visit) {
        openRelease = visit;
        if (available != null) {
            heading = AppName + " " + available + " 已发布";
            message = "点击前往 GitHub 下载新版";
            timer.Interval = ReleaseDisplayMs;
            Cursor = Cursors.Hand;
        } else {
            heading = ending ? AppName : (automatic ? "海克斯助手已随联盟启动" : "海克斯助手已启动");
            message = ending ? ClosingText : "进入选人后，自动显示排位与大乱斗对局辅助。";
        }
        Text = heading;
        AccessibleDescription = message;
        StartPosition = FormStartPosition.Manual;
        FormBorderStyle = FormBorderStyle.None;
        AutoScaleMode = AutoScaleMode.None;
        ShowInTaskbar = false;
        TopMost = true;
        DoubleBuffered = true;
        BackColor = Color.FromArgb(2, 12, 21);
        scale = Math.Max(1f, dpi / 96f);
        titleFont = new Font("Microsoft YaHei UI", Px(16), FontStyle.Bold, GraphicsUnit.Pixel);
        bodyFont = new Font("Microsoft YaHei UI", Px(14), FontStyle.Regular, GraphicsUnit.Pixel);
        if (File.Exists(logo)) {
            using (var img = Image.FromFile(logo)) icon = new Bitmap(img);
        }
        int w = Math.Min(Px(available == null ? 414 : 324), area.Width - Px(24)), h = Px(96);
        Bounds = new Rectangle(area.Right - w - Px(12), area.Bottom - h - Px(12), w, h);
        timer.Tick += delegate { Close(); };
        Shown += delegate { timer.Start(); };
        MouseClick += delegate(object sender, MouseEventArgs e) {
            bool visitPage = openRelease != null && e.Button == MouseButtons.Left && !CloseArea.Contains(e.Location);
            Close();
            if (visitPage) openRelease();
        };
    }
    Rectangle CloseArea { get { return new Rectangle(Width - Px(34), 0, Px(34), Px(34)); } }
    int Px(int size) { return (int)Math.Round(size * scale); }
    protected override void OnPaint(PaintEventArgs e) {
        base.OnPaint(e);
        var g = e.Graphics;
        using (var pen = new Pen(Color.FromArgb(171, 143, 86), Px(1)))
            g.DrawRectangle(pen, 0, 0, Width - 1, Height - 1);
        int x = Px(82);
        if (icon != null) {
            g.InterpolationMode = System.Drawing.Drawing2D.InterpolationMode.HighQualityBicubic;
            g.DrawImage(icon, Px(16), Px(22), Px(52), Px(52));
        }
        var style = TextFormatFlags.NoPadding | TextFormatFlags.NoPrefix;
        if (openRelease != null)
            TextRenderer.DrawText(g, "×", titleFont, CloseArea, Color.FromArgb(205,194,169),
                style | TextFormatFlags.VerticalCenter | TextFormatFlags.HorizontalCenter | TextFormatFlags.SingleLine);
        TextRenderer.DrawText(g, heading, titleFont, new Rectangle(x, Px(17), Width-x-Px(openRelease == null ? 10 : 34), Px(26)),
            Color.FromArgb(240,230,210), style | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis);
        TextRenderer.DrawText(g, message, bodyFont, new Rectangle(x, Px(49), Width-x-Px(10), Px(43)),
            openRelease == null ? Color.FromArgb(205, 194, 169) : Color.FromArgb(234, 204, 135), style | TextFormatFlags.WordBreak);
    }
    protected override void Dispose(bool disposing) {
        if (disposing) {
            if (current == this) current = null;
            timer.Dispose();
            if (icon != null) icon.Dispose();
            titleFont.Dispose();
            bodyFont.Dispose();
        }
        base.Dispose(disposing);
    }
    internal static void Notify(Form host, bool ending, bool automatic) {
        ShowNotice(host, ending, automatic, null, null);
    }
    internal static void NotifyRelease(Form host, Version available, Action visit) {
        ShowNotice(host, false, false, available, visit);
    }
    internal static void HideRelease() {
        if (current != null && current.openRelease != null) current.Close();
    }
    static void ShowNotice(Form host, bool ending, bool automatic, Version available, Action visit) {
        try {
            if (current != null) current.Close();
            var area = Screen.FromHandle(host.Handle).WorkingArea;
            using (var g = host.CreateGraphics()) {
                current = new StartupNotification(ending, automatic,
                    Path.Combine(Program.Bundle, @"resources\desktop\notification-logo.png"), area, g.DpiX, available, visit);
            }
            current.Show();
        } catch (Exception ex) { Program.Log("notification: " + ex.Message); }
    }
}
