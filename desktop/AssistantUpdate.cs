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
            // The standalone .NET Framework launcher can inherit only SSL 3 / TLS 1.0.
            // Keep OS negotiation (0) and modern protocol sets unchanged.
            var protocols = ServicePointManager.SecurityProtocol;
            const SecurityProtocolType legacy = SecurityProtocolType.Ssl3 | SecurityProtocolType.Tls | SecurityProtocolType.Tls11;
            if (protocols != 0 && (protocols & ~legacy) == 0)
                ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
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

    internal sealed class Result {
        internal readonly string Message;
        // Set only if the published release is newer than both local copies.
        internal readonly Version Available;
        internal Result(string message, Version available = null) {
            Message = message;
            Available = available;
        }
    }

    internal static Result Compare(Version current, Version linked, Version published) {
        if (published != null && published > current && (linked == null || published > linked))
            return new Result("发现新版 " + published, published);
        if (linked != null && linked > current)
            return new Result("本机已有新版 " + linked + "，退出后从开始菜单重新打开");
        if (published == null) return new Result("当前版本 " + current + "  ·  暂未开通在线更新");
        return new Result(current == published ? current + " 已是最新版" : "当前版本 " + current + " 高于发布版 " + published);
    }

    internal static string Describe(Version current, Version linked, Version published) {
        return Compare(current, linked, published).Message;
    }

    internal static string Failure(Exception error) {
        var web = error as WebException;
        if (web != null) {
            using (var response = web.Response as HttpWebResponse) {
                if (response != null) return "读取版本清单失败（HTTP " + (int)response.StatusCode + "）";
            }
            if (web.Status == WebExceptionStatus.Timeout) return "检查超时，请稍后重试";
            if (web.Status == WebExceptionStatus.SecureChannelFailure || web.Status == WebExceptionStatus.TrustFailure)
                return "GitHub 安全连接失败";
            return "无法连接 GitHub\n请检查网络";
        }
        if (error is InvalidDataException || error is SerializationException) return "版本清单格式错误";
        return "检查失败，请稍后重试";
    }

    internal static Result Inspect(string label) {
        Version current;
        if (!Version.TryParse(label, out current)) return new Result("预览版暂不支持检查更新");
        Version linked = null;
        try { linked = LeagueAutoStart.LinkedVersion(); }
        catch (Exception) { /* A missing or inaccessible linkage must not prevent online checks. */ }
        try { return Compare(current, linked, PublishedVersion()); }
        catch (Exception error) {
            if (linked != null && linked > current) return Compare(current, linked, null);
            return new Result(Failure(error));
        }
    }

    internal static string Check(string label) { return Inspect(label).Message; }
}
