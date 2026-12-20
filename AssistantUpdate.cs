using System;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;

// This is a read-only version check. The statistics feed has a separate lifecycle.
internal static class AssistantUpdate {
    [DataContract]
    sealed class Release {
        [DataMember(Name="version", IsRequired=true)] public string Version;
    }

    internal static Version ReadVersion(Stream body) {
        const int limit = 16384;
        var bytes = new byte[limit + 1];
        int count = 0, n;
        while (count <= limit && (n = body.Read(bytes, count, bytes.Length - count)) != 0)
            count += n;
        if (count > limit) throw new InvalidDataException();
        using (var data = new MemoryStream(bytes, 0, count)) {
            var release = (Release)new DataContractJsonSerializer(typeof(Release)).ReadObject(data);
            Version version;
            if (release == null || !Version.TryParse(release.Version, out version) ||
                version.Build < 0 || version.Revision >= 0 || version.ToString() != release.Version)
                throw new InvalidDataException();
            return version;
        }
    }

    static Version PublishedVersion() {
        using (var source = Assembly.GetExecutingAssembly().GetManifestResourceStream("Rune.assistant.update")) {
            if (source == null) return null;
            Uri address;
            using (var reader = new StreamReader(source)) address = new Uri(reader.ReadToEnd());
            if (address.Scheme != Uri.UriSchemeHttps || address.UserInfo.Length > 0) throw new InvalidDataException();
            var request = (HttpWebRequest)WebRequest.Create(address);
            request.Timeout = request.ReadWriteTimeout = 5000;
            request.AllowAutoRedirect = false;
            request.CachePolicy = new System.Net.Cache.RequestCachePolicy(System.Net.Cache.RequestCacheLevel.NoCacheNoStore);
            using (var response = (HttpWebResponse)request.GetResponse()) {
                if (response.StatusCode != HttpStatusCode.OK) throw new InvalidDataException();
                using (var stream = response.GetResponseStream()) return ReadVersion(stream);
            }
        }
    }

    internal static string Describe(Version current, Version linked, Version published) {
        if (published != null && published > current && (linked == null || published > linked))
            return "发现新版助手 " + published + "  ·  当前 " + current;
        if (linked != null && linked > current) return "本机已有新版 " + linked + "，退出后从开始菜单重新打开";
        if (published == null) return "当前版本 " + current + "  ·  暂未开通在线更新";
        return current == published ? "助手 " + current + " 已是最新版" : "当前版本 " + current + " 高于发布版 " + published;
    }

    internal static string Check(string label) {
        Version current;
        if (!Version.TryParse(label, out current)) return "预览版暂不支持检查更新";
        Version linked = null;
        try { linked = LeagueAutoStart.LinkedVersion(); }
        catch (Exception) { /* A missing or inaccessible linkage must not prevent online checks. */ }
        try { return Describe(current, linked, PublishedVersion()); }
        catch (Exception) {
            if (linked != null && linked > current) return Describe(current, linked, null);
            return "暂时无法检查助手版本，请稍后重试";
        }
    }
}
