using System;
using System.IO;
using System.Net;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

// GitHub Release auto-updater:
// - Public zero-token primary path: 302 redirect from /releases/latest -> direct SHA256SUMS.txt & EXE download (zero API quota).
// - Optional encrypted GitHub token (Windows DPAPI CurrentUser) for private repos or REST API fallback.
// - Two-step private asset download: Authorization is NEVER sent to redirect targets.
// - Mandatory SHA256SUMS.txt + PE header verification (no skip switch).
// - In-match protection: never interrupts or restarts during active matches.
internal static class AssistantUpdate {
    internal const string DefaultRepo = "JDangy/Hextech-ARAM-Cheat-Sheet";
    internal const string DefaultWebBase = "https://github.com";
    internal const string DefaultApiBase = "https://api.github.com";
    internal const string UserAgent = "HextechAssistant-Updater/1";
    internal const string ApiVersion = "2022-11-28";
    internal const int MaxReleaseJsonBytes = 524288;
    internal const int MaxShaSumsBytes = 65536;
    internal const int MaxTransientRetries = 3;
    internal const string MissingTokenPrompt = "公开版免口令即可检查更新；如使用私有仓库，请先在「系统 → 启动与诊断 → 助手自动更新」填入可选口令";

    static readonly Regex RepoRegex = new Regex(@"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", RegexOptions.CultureInvariant);
    static readonly Regex ShaLineRegex = new Regex(@"^([0-9a-fA-F]{64})[ \t]+\*?(.+)$", RegexOptions.CultureInvariant);
    static readonly Regex ContentRangeRegex = new Regex(@"^bytes\s+([0-9]+)-([0-9]+)/([0-9]+)$", RegexOptions.CultureInvariant | RegexOptions.IgnoreCase);
    static readonly Regex UpdateFileRegex = new Regex(@"^HextechAssistant-([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})\.exe(\.part)?$", RegexOptions.CultureInvariant | RegexOptions.IgnoreCase);
    static readonly byte[] TokenEntropy = Encoding.UTF8.GetBytes("HextechAssistantJD.Updater.v1");

    [DataContract]
    internal sealed class UpdaterConfig {
        [DataMember(Name = "repo")] public string repo;
        [DataMember(Name = "tokenProtected")] public string tokenProtected;
        [DataMember(Name = "autoCheckOnStartup")] public bool? autoCheckOnStartup;

        internal string EffectiveRepo {
            get { return IsValidRepo(repo) ? repo.Trim() : DefaultRepo; }
        }
        internal bool AutoCheck {
            get { return !autoCheckOnStartup.HasValue || autoCheckOnStartup.Value; }
        }
        internal bool HasProtectedToken {
            get { return !String.IsNullOrWhiteSpace(tokenProtected); }
        }
        internal string ReadToken() {
            return UnprotectToken(tokenProtected);
        }
    }

    [DataContract]
    sealed class GitHubAsset {
        [DataMember(Name = "id")] public long id;
        [DataMember(Name = "name")] public string name;
        [DataMember(Name = "url")] public string url;
        [DataMember(Name = "size")] public long size;
        [DataMember(Name = "state")] public string state;
    }

    [DataContract]
    sealed class GitHubRelease {
        [DataMember(Name = "id")] public long id;
        [DataMember(Name = "tag_name")] public string tag_name;
        [DataMember(Name = "draft")] public bool draft;
        [DataMember(Name = "prerelease")] public bool prerelease;
        [DataMember(Name = "assets")] public GitHubAsset[] assets;
    }

    sealed class IncompleteReleaseException : Exception {
        internal IncompleteReleaseException(string message) : base(message) { }
    }

    internal sealed class ReleaseAssetInfo {
        internal readonly long Id;
        internal readonly string Name;
        internal readonly string ApiUrl;
        internal readonly long Size;
        internal readonly bool IsDirectWebUrl;
        internal ReleaseAssetInfo(string name, string apiUrl, long size, long id = 0, bool isDirectWebUrl = false) {
            Id = id;
            Name = name;
            ApiUrl = apiUrl;
            Size = size;
            IsDirectWebUrl = isDirectWebUrl;
        }
    }

    internal sealed class ReleaseInfo {
        internal readonly string Repo;
        internal readonly long ReleaseId;
        internal readonly Version Version;
        internal readonly string TagName;
        internal readonly ReleaseAssetInfo ExeAsset;
        internal readonly ReleaseAssetInfo ShaAsset;
        internal readonly bool IsPublicWeb;
        internal ReleaseInfo(Version version, string tagName, ReleaseAssetInfo exeAsset, ReleaseAssetInfo shaAsset,
                             string repo = null, long releaseId = 0, bool isPublicWeb = false) {
            Repo = String.IsNullOrWhiteSpace(repo) ? null : repo.Trim();
            ReleaseId = releaseId;
            Version = version;
            TagName = tagName;
            ExeAsset = exeAsset;
            ShaAsset = shaAsset;
            IsPublicWeb = isPublicWeb;
        }
        internal ReleaseInfo WithRepo(string repo) {
            return new ReleaseInfo(Version, TagName, ExeAsset, ShaAsset, repo, ReleaseId, IsPublicWeb);
        }
    }

    internal sealed class Result {
        internal readonly string Message;
        internal readonly Version Available;
        internal readonly ReleaseInfo Release;
        internal readonly bool NeedsToken;
        internal readonly bool SkippedNoToken;
        internal readonly bool IsError;

        internal Result(string message, Version available = null, ReleaseInfo release = null,
                        bool needsToken = false, bool skippedNoToken = false, bool isError = false) {
            Message = message;
            Available = available;
            Release = release;
            NeedsToken = needsToken;
            SkippedNoToken = skippedNoToken;
            IsError = isError;
        }
    }

    internal sealed class DownloadResult {
        internal readonly bool Succeeded;
        internal readonly string FilePath;
        internal readonly string Sha256;
        internal readonly Version Version;
        internal readonly string Message;
        internal readonly string Repo;
        internal readonly long ReleaseId;
        internal readonly long AssetId;
        internal readonly bool UsedToken;

        internal DownloadResult(bool succeeded, string filePath, string sha256, Version version, string message,
                                string repo = null, long releaseId = 0, long assetId = 0, bool usedToken = false) {
            Succeeded = succeeded;
            FilePath = filePath;
            Sha256 = sha256;
            Version = version;
            Message = message;
            Repo = String.IsNullOrWhiteSpace(repo) ? null : repo.Trim();
            ReleaseId = releaseId;
            AssetId = assetId;
            UsedToken = usedToken;
        }

        internal bool MatchesSource(string currentRepo, ReleaseInfo currentRelease = null) {
            if (!Succeeded || Version == null || String.IsNullOrWhiteSpace(Sha256)) return false;
            string expectedRepo = String.IsNullOrWhiteSpace(currentRepo) ? DefaultRepo : currentRepo.Trim();
            if (!String.IsNullOrWhiteSpace(Repo) && !String.Equals(Repo, expectedRepo, StringComparison.OrdinalIgnoreCase))
                return false;
            if (String.IsNullOrWhiteSpace(Repo) && !String.Equals(DefaultRepo, expectedRepo, StringComparison.OrdinalIgnoreCase))
                return false;
            if (currentRelease != null) {
                if (!String.IsNullOrWhiteSpace(currentRelease.Repo) && !String.Equals(currentRelease.Repo, expectedRepo, StringComparison.OrdinalIgnoreCase))
                    return false;
                if (currentRelease.Version != null && currentRelease.Version != Version)
                    return false;
                if ((ReleaseId > 0 || currentRelease.ReleaseId > 0) && ReleaseId != currentRelease.ReleaseId)
                    return false;
                long curAssetId = currentRelease.ExeAsset != null ? currentRelease.ExeAsset.Id : 0;
                if ((AssetId > 0 || curAssetId > 0) && AssetId != curAssetId)
                    return false;
            }
            return true;
        }
    }

    internal static bool IsStagedUpdateEligible(DownloadResult staged, string currentRepo, bool hasToken, ReleaseInfo currentRelease = null) {
        if (staged == null || !staged.Succeeded) return false;
        if (staged.UsedToken && !hasToken) return false;
        return staged.MatchesSource(currentRepo, currentRelease);
    }

    internal static string DefaultConfigPath() {
        return Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            @"HextechAssistantJD\updater-config.json");
    }

    internal static string DefaultUpdatesDir() {
        return Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            @"HextechAssistantJD\updates");
    }

    internal static bool IsValidRepo(string repo) {
        if (String.IsNullOrWhiteSpace(repo)) return false;
        string trimmed = repo.Trim();
        if (!RepoRegex.IsMatch(trimmed)) return false;
        string[] parts = trimmed.Split('/');
        if (parts.Length != 2) return false;
        foreach (string part in parts) {
            if (part == "." || part == ".." || part.Contains("..")) return false;
        }
        return true;
    }

    internal static string ProtectToken(string plainToken) {
        if (String.IsNullOrWhiteSpace(plainToken)) return null;
        byte[] raw = Encoding.UTF8.GetBytes(plainToken.Trim());
        try {
            byte[] protectedBytes = ProtectedData.Protect(raw, TokenEntropy, DataProtectionScope.CurrentUser);
            return Convert.ToBase64String(protectedBytes);
        } finally {
            Array.Clear(raw, 0, raw.Length);
        }
    }

    internal static string UnprotectToken(string protectedBase64) {
        if (String.IsNullOrWhiteSpace(protectedBase64)) return null;
        byte[] cipher = null;
        byte[] plain = null;
        try {
            cipher = Convert.FromBase64String(protectedBase64.Trim());
            plain = ProtectedData.Unprotect(cipher, TokenEntropy, DataProtectionScope.CurrentUser);
            string token = Encoding.UTF8.GetString(plain).Trim();
            return String.IsNullOrWhiteSpace(token) ? null : token;
        } catch (FormatException) {
            return null;
        } catch (CryptographicException) {
            return null;
        } finally {
            if (plain != null) Array.Clear(plain, 0, plain.Length);
            if (cipher != null) Array.Clear(cipher, 0, cipher.Length);
        }
    }

    internal static UpdaterConfig LoadConfig(string configPath = null) {
        string path = String.IsNullOrWhiteSpace(configPath) ? DefaultConfigPath() : configPath;
        var fallback = new UpdaterConfig { repo = DefaultRepo, autoCheckOnStartup = true };
        try {
            if (!File.Exists(path)) return fallback;
            var info = new FileInfo(path);
            if (info.Length <= 0 || info.Length > 65536) return fallback;
            using (var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
                var loaded = (UpdaterConfig)new DataContractJsonSerializer(typeof(UpdaterConfig)).ReadObject(stream);
                if (loaded == null) return fallback;
                if (!IsValidRepo(loaded.repo)) loaded.repo = DefaultRepo;
                if (!loaded.autoCheckOnStartup.HasValue) loaded.autoCheckOnStartup = true;
                return loaded;
            }
        } catch (IOException) {
            return fallback;
        } catch (UnauthorizedAccessException) {
            return fallback;
        } catch (SerializationException) {
            return fallback;
        }
    }

    static void WriteConfigAtomic(UpdaterConfig config, string path) {
        string dir = Path.GetDirectoryName(path);
        if (!String.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try {
            using (var stream = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                new DataContractJsonSerializer(typeof(UpdaterConfig)).WriteObject(stream, config);
                stream.Flush(true);
            }
            if (File.Exists(path)) File.Replace(temp, path, null);
            else File.Move(temp, path);
        } finally {
            TryDeleteFile(temp);
        }
    }

    internal static UpdaterConfig SaveConfig(string repo, string plainToken, bool keepExistingTokenIfBlank,
                                             bool autoCheckOnStartup = true, string configPath = null) {
        string normalizedRepo = String.IsNullOrWhiteSpace(repo) ? DefaultRepo : repo.Trim();
        if (!IsValidRepo(normalizedRepo))
            throw new ArgumentException("更新仓库格式无效，应为 owner/repo");
        string path = String.IsNullOrWhiteSpace(configPath) ? DefaultConfigPath() : configPath;
        string tokenProtected = null;
        if (!String.IsNullOrWhiteSpace(plainToken)) {
            tokenProtected = ProtectToken(plainToken);
        } else if (keepExistingTokenIfBlank) {
            tokenProtected = LoadConfig(path).tokenProtected;
        }
        var updated = new UpdaterConfig {
            repo = normalizedRepo,
            tokenProtected = tokenProtected,
            autoCheckOnStartup = autoCheckOnStartup
        };
        WriteConfigAtomic(updated, path);
        return updated;
    }

    internal static UpdaterConfig ClearToken(string configPath = null) {
        string path = String.IsNullOrWhiteSpace(configPath) ? DefaultConfigPath() : configPath;
        var current = LoadConfig(path);
        current.tokenProtected = null;
        WriteConfigAtomic(current, path);
        return current;
    }

    internal static Version ParseTagVersion(string tag) {
        if (String.IsNullOrWhiteSpace(tag)) return null;
        string cleaned = tag.Trim();
        if (cleaned.StartsWith("v", StringComparison.OrdinalIgnoreCase))
            cleaned = cleaned.Substring(1);
        Version parsed;
        if (!Version.TryParse(cleaned, out parsed)) return null;
        if (parsed.Build < 0 || parsed.Revision >= 0 || parsed.ToString() != cleaned) return null;
        return parsed;
    }

    internal static Uri ValidateEndpointUri(string rawUrl, bool allowLoopbackHttp = false) {
        if (String.IsNullOrWhiteSpace(rawUrl)) throw new InvalidDataException("Empty URL");
        Uri uri;
        if (!Uri.TryCreate(rawUrl.Trim(), UriKind.Absolute, out uri))
            throw new InvalidDataException("Invalid URL");
        if (!String.IsNullOrEmpty(uri.UserInfo))
            throw new InvalidDataException("URL credentials are not allowed");
        if (uri.Scheme == Uri.UriSchemeHttps) return uri;
        if (allowLoopbackHttp && uri.Scheme == Uri.UriSchemeHttp &&
            (String.Equals(uri.Host, "127.0.0.1", StringComparison.OrdinalIgnoreCase) ||
             String.Equals(uri.Host, "localhost", StringComparison.OrdinalIgnoreCase))) {
            return uri;
        }
        throw new InvalidDataException("Unsupported URL scheme");
    }

    internal static ReleaseInfo ParseReleaseJson(Stream body, bool allowLoopbackHttp = false) {
        byte[] bytes = ReadStreamBounded(body, MaxReleaseJsonBytes);
        GitHubRelease release;
        using (var data = new MemoryStream(bytes, 0, bytes.Length)) {
            release = (GitHubRelease)new DataContractJsonSerializer(typeof(GitHubRelease)).ReadObject(data);
        }
        if (release == null) throw new InvalidDataException("Empty release payload");
        if (release.draft) return null;
        Version version = ParseTagVersion(release.tag_name);
        if (version == null) throw new InvalidDataException("Invalid release tag");
        string expectedExe = "HextechAssistant-" + version + ".exe";
        ReleaseAssetInfo exeAsset = null;
        ReleaseAssetInfo shaAsset = null;
        if (release.assets != null) {
            foreach (var asset in release.assets) {
                if (asset == null || String.IsNullOrWhiteSpace(asset.name) || String.IsNullOrWhiteSpace(asset.url))
                    continue;
                if (!String.Equals(asset.state, "uploaded", StringComparison.OrdinalIgnoreCase))
                    continue;
                if (String.Equals(asset.name.Trim(), expectedExe, StringComparison.OrdinalIgnoreCase)) {
                    if (asset.size <= 0) continue;
                    ValidateEndpointUri(asset.url, allowLoopbackHttp);
                    exeAsset = new ReleaseAssetInfo(expectedExe, asset.url.Trim(), asset.size, asset.id);
                } else if (String.Equals(asset.name.Trim(), "SHA256SUMS.txt", StringComparison.OrdinalIgnoreCase)) {
                    if (asset.size <= 0 || asset.size > MaxShaSumsBytes) continue;
                    ValidateEndpointUri(asset.url, allowLoopbackHttp);
                    shaAsset = new ReleaseAssetInfo("SHA256SUMS.txt", asset.url.Trim(), asset.size, asset.id);
                }
            }
        }
        if (exeAsset == null || shaAsset == null)
            throw new IncompleteReleaseException("发布包正在上传或缺少校验清单，请稍后再试");
        return new ReleaseInfo(version, release.tag_name.Trim(), exeAsset, shaAsset, null, release.id);
    }

    internal static string ParseExpectedSha256(string sha256SumsText, string expectedFileName) {
        if (String.IsNullOrWhiteSpace(sha256SumsText) || String.IsNullOrWhiteSpace(expectedFileName))
            return null;
        string target = expectedFileName.Trim();
        using (var reader = new StringReader(sha256SumsText)) {
            string line;
            while ((line = reader.ReadLine()) != null) {
                string cleaned = line.Trim().TrimStart('\uFEFF');
                if (cleaned.Length == 0 || cleaned.StartsWith("#", StringComparison.Ordinal)) continue;
                Match match = ShaLineRegex.Match(cleaned);
                if (!match.Success) continue;
                string hash = match.Groups[1].Value.ToLowerInvariant();
                string name = match.Groups[2].Value.Trim();
                if (name.StartsWith("./", StringComparison.Ordinal)) name = name.Substring(2);
                if (name.IndexOf('/') >= 0 || name.IndexOf('\\') >= 0 || name.Contains("..")) continue;
                if (String.Equals(name, target, StringComparison.OrdinalIgnoreCase))
                    return hash;
            }
        }
        return null;
    }

    static void EnsureTls12() {
        var protocols = ServicePointManager.SecurityProtocol;
        const SecurityProtocolType legacy = SecurityProtocolType.Ssl3 | SecurityProtocolType.Tls | SecurityProtocolType.Tls11;
        if (protocols != 0 && (protocols & ~legacy) == 0)
            ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
    }

    static HttpWebRequest CreateApiRequest(Uri uri, string token, string accept, int timeoutMs) {
        EnsureTls12();
        var request = (HttpWebRequest)WebRequest.Create(uri);
        request.Method = "GET";
        request.Accept = accept;
        request.UserAgent = UserAgent;
        if (!String.IsNullOrWhiteSpace(token)) {
            request.Headers["Authorization"] = "Bearer " + token;
        }
        request.Headers["X-GitHub-Api-Version"] = ApiVersion;
        request.AllowAutoRedirect = false;
        request.Timeout = request.ReadWriteTimeout = timeoutMs;
        request.CachePolicy = new System.Net.Cache.RequestCachePolicy(System.Net.Cache.RequestCacheLevel.NoCacheNoStore);
        return request;
    }

    static HttpWebResponse OpenPublicDownloadResponse(Uri startUri, long rangeOffset, int timeoutMs,
                                                      bool allowLoopbackHttp, int maxRedirects = 5, params int[] extraAllowedCodes) {
        Uri current = startUri;
        int[] redirectCodes = new int[] { 301, 302, 303, 307, 308 };
        var allowed = new int[redirectCodes.Length + (extraAllowedCodes == null ? 0 : extraAllowedCodes.Length)];
        Array.Copy(redirectCodes, 0, allowed, 0, redirectCodes.Length);
        if (extraAllowedCodes != null && extraAllowedCodes.Length > 0)
            Array.Copy(extraAllowedCodes, 0, allowed, redirectCodes.Length, extraAllowedCodes.Length);
        for (int hop = 0; hop <= maxRedirects; hop++) {
            var request = CreateSignedDownloadRequest(current, rangeOffset, timeoutMs);
            var response = GetResponseAllowingStatus(request, allowed);
            int code = (int)response.StatusCode;
            if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                string location = response.Headers["Location"];
                response.Dispose();
                if (String.IsNullOrWhiteSpace(location))
                    throw new InvalidDataException("Redirect missing Location header");
                Uri resolved;
                if (!Uri.TryCreate(current, location.Trim(), out resolved))
                    throw new InvalidDataException("Invalid redirect Location");
                current = ValidateEndpointUri(resolved.AbsoluteUri, allowLoopbackHttp);
                continue;
            }
            return response;
        }
        throw new InvalidDataException("Too many redirects");
    }

    static HttpWebRequest CreateSignedDownloadRequest(Uri uri, long rangeOffset, int timeoutMs) {
        EnsureTls12();
        var request = (HttpWebRequest)WebRequest.Create(uri);
        request.Method = "GET";
        request.UserAgent = UserAgent;
        // CRITICAL: Never attach Authorization or GitHub API headers to the signed redirect target.
        request.AllowAutoRedirect = false;
        request.Timeout = request.ReadWriteTimeout = timeoutMs;
        request.CachePolicy = new System.Net.Cache.RequestCachePolicy(System.Net.Cache.RequestCacheLevel.NoCacheNoStore);
        if (rangeOffset > 0) request.AddRange(rangeOffset);
        return request;
    }

    static HttpWebResponse GetResponseAllowingStatus(HttpWebRequest request, params int[] allowedCodes) {
        try {
            return (HttpWebResponse)request.GetResponse();
        } catch (WebException ex) {
            var response = ex.Response as HttpWebResponse;
            if (response != null) {
                int code = (int)response.StatusCode;
                for (int i = 0; i < allowedCodes.Length; i++) {
                    if (allowedCodes[i] == code) return response;
                }
            }
            throw;
        }
    }

    static byte[] ReadStreamBounded(Stream stream, int maxBytes) {
        var buffer = new byte[8192];
        using (var memory = new MemoryStream()) {
            int n;
            while ((n = stream.Read(buffer, 0, buffer.Length)) > 0) {
                if (memory.Length + n > maxBytes)
                    throw new InvalidDataException("Response exceeds size limit");
                memory.Write(buffer, 0, n);
            }
            return memory.ToArray();
        }
    }

    internal static Uri ResolveAssetRedirect(string assetApiUrl, string token, bool allowLoopbackHttp = false, int timeoutMs = 15000) {
        Uri apiUri = ValidateEndpointUri(assetApiUrl, allowLoopbackHttp);
        var request = CreateApiRequest(apiUri, token, "application/octet-stream", timeoutMs);
        using (var response = GetResponseAllowingStatus(request, 302, 303, 307, 308)) {
            int code = (int)response.StatusCode;
            if (code != 302 && code != 303 && code != 307 && code != 308)
                throw new InvalidDataException("Expected asset redirect, got HTTP " + code);
            string location = response.Headers["Location"];
            if (String.IsNullOrWhiteSpace(location))
                throw new InvalidDataException("Redirect missing Location header");
            Uri resolved;
            if (!Uri.TryCreate(apiUri, location.Trim(), out resolved))
                throw new InvalidDataException("Invalid redirect Location");
            return ValidateEndpointUri(resolved.AbsoluteUri, allowLoopbackHttp);
        }
    }

    static bool IsTransientError(Exception error) {
        if (error is IOException && !(error is InvalidDataException)) return true;
        var web = error as WebException;
        if (web == null) return false;
        using (var response = web.Response as HttpWebResponse) {
            if (response != null) {
                int code = (int)response.StatusCode;
                return code == 408 || code == 500 || code == 502 || code == 503 || code == 504;
            }
        }
        return web.Status == WebExceptionStatus.Timeout
            || web.Status == WebExceptionStatus.ConnectFailure
            || web.Status == WebExceptionStatus.ConnectionClosed
            || web.Status == WebExceptionStatus.KeepAliveFailure
            || web.Status == WebExceptionStatus.ReceiveFailure
            || web.Status == WebExceptionStatus.SendFailure
            || web.Status == WebExceptionStatus.PipelineFailure
            || web.Status == WebExceptionStatus.NameResolutionFailure;
    }

    static byte[] DownloadSmallAsset(ReleaseAssetInfo asset, string token, int maxBytes,
                                     CancellationToken cancel, bool allowLoopbackHttp, int retryDelayMs) {
        if (!asset.IsDirectWebUrl) {
            return DownloadSmallAssetTwoStep(asset.ApiUrl, token, maxBytes, cancel, allowLoopbackHttp, retryDelayMs);
        }
        Exception last = null;
        for (int attempt = 0; attempt <= MaxTransientRetries; attempt++) {
            cancel.ThrowIfCancellationRequested();
            try {
                Uri target = ValidateEndpointUri(asset.ApiUrl, allowLoopbackHttp);
                using (var response = OpenPublicDownloadResponse(target, 0, 20000, allowLoopbackHttp, 5, 404)) {
                    int code = (int)response.StatusCode;
                    if (code == 404)
                        throw new IncompleteReleaseException("发布包正在上传或缺少校验清单，请稍后再试");
                    if (code != 200)
                        throw new InvalidDataException("Unexpected HTTP status " + code);
                    using (var stream = response.GetResponseStream()) {
                        if (stream == null) throw new InvalidDataException("Empty response stream");
                        return ReadStreamBounded(stream, maxBytes);
                    }
                }
            } catch (Exception ex) {
                if (ex is OperationCanceledException || ex is IncompleteReleaseException || !IsTransientError(ex) || attempt >= MaxTransientRetries)
                    throw;
                last = ex;
                WaitRetryDelay(retryDelayMs * (attempt + 1), cancel);
            }
        }
        throw last ?? new IOException("Download failed");
    }

    static byte[] DownloadSmallAssetTwoStep(string assetApiUrl, string token, int maxBytes,
                                            CancellationToken cancel, bool allowLoopbackHttp, int retryDelayMs) {
        Exception last = null;
        for (int attempt = 0; attempt <= MaxTransientRetries; attempt++) {
            cancel.ThrowIfCancellationRequested();
            try {
                Uri location = ResolveAssetRedirect(assetApiUrl, token, allowLoopbackHttp, 15000);
                var dl = CreateSignedDownloadRequest(location, 0, 20000);
                using (var response = (HttpWebResponse)dl.GetResponse()) {
                    if (response.StatusCode != HttpStatusCode.OK)
                        throw new InvalidDataException("Unexpected HTTP status " + (int)response.StatusCode);
                    using (var stream = response.GetResponseStream()) {
                        if (stream == null) throw new InvalidDataException("Empty response stream");
                        return ReadStreamBounded(stream, maxBytes);
                    }
                }
            } catch (Exception ex) {
                if (ex is OperationCanceledException || !IsTransientError(ex) || attempt >= MaxTransientRetries)
                    throw;
                last = ex;
                WaitRetryDelay(retryDelayMs * (attempt + 1), cancel);
            }
        }
        throw last ?? new IOException("Download failed");
    }

    static void WaitRetryDelay(int delayMs, CancellationToken cancel) {
        if (delayMs <= 0) return;
        if (cancel.CanBeCanceled) cancel.WaitHandle.WaitOne(delayMs);
        else Thread.Sleep(delayMs);
        cancel.ThrowIfCancellationRequested();
    }

    internal static bool HasValidPeHeader(string filePath) {
        try {
            using (var stream = new FileStream(filePath, FileMode.Open, FileAccess.Read, FileShare.Read)) {
                if (stream.Length < 64) return false;
                byte[] magic = new byte[2];
                return stream.Read(magic, 0, 2) == 2 && magic[0] == 0x4D && magic[1] == 0x5A;
            }
        } catch (IOException) {
            return false;
        } catch (UnauthorizedAccessException) {
            return false;
        }
    }

    internal static string ComputeFileSha256(string filePath) {
        using (var stream = new FileStream(filePath, FileMode.Open, FileAccess.Read, FileShare.Read))
        using (var sha = SHA256.Create()) {
            byte[] hash = sha.ComputeHash(stream);
            return BitConverter.ToString(hash).Replace("-", "").ToLowerInvariant();
        }
    }

    internal static bool VerifyFileIntegrity(string filePath, long expectedSize, string expectedSha256, out string actualSha256) {
        actualSha256 = null;
        if (String.IsNullOrWhiteSpace(filePath) || String.IsNullOrWhiteSpace(expectedSha256) || !File.Exists(filePath))
            return false;
        try {
            var info = new FileInfo(filePath);
            if (expectedSize > 0 && info.Length != expectedSize) return false;
            if (!HasValidPeHeader(filePath)) return false;
            actualSha256 = ComputeFileSha256(filePath);
            return String.Equals(actualSha256, expectedSha256.Trim(), StringComparison.OrdinalIgnoreCase);
        } catch (IOException) {
            return false;
        } catch (UnauthorizedAccessException) {
            return false;
        }
    }

    internal static DownloadResult DownloadAndVerify(ReleaseInfo release, string token, string updatesDir = null,
                                                     Action<long, long> onProgress = null,
                                                     CancellationToken cancel = default(CancellationToken),
                                                     bool allowLoopbackHttp = false, int retryDelayMs = 600) {
        if (release == null || release.ExeAsset == null || release.ShaAsset == null)
            return new DownloadResult(false, null, null, null, "更新信息不完整，请重新检查更新");
        bool usedToken = !String.IsNullOrWhiteSpace(token);
        if (!release.ExeAsset.IsDirectWebUrl && !release.ShaAsset.IsDirectWebUrl && !usedToken)
            return new DownloadResult(false, null, null, release.Version, MissingTokenPrompt,
                release.Repo, release.ReleaseId, release.ExeAsset.Id, false);

        string dir = String.IsNullOrWhiteSpace(updatesDir) ? DefaultUpdatesDir() : updatesDir;
        string finalPath = null;
        string partPath = null;

        try {
            if (File.Exists(dir))
                throw new IOException("更新目录路径已被同名文件占用", unchecked((int)0x800700B7));
            Directory.CreateDirectory(dir);
            finalPath = Path.Combine(dir, release.ExeAsset.Name);
            partPath = finalPath + ".part";

            // 1. Download and parse SHA256SUMS.txt (direct public web redirect OR two-step API redirect without auth on redirect target).
            byte[] shaBytes = DownloadSmallAsset(
                release.ShaAsset, token, MaxShaSumsBytes, cancel, allowLoopbackHttp, retryDelayMs);
            string shaText = Encoding.UTF8.GetString(shaBytes);
            string expectedSha = ParseExpectedSha256(shaText, release.ExeAsset.Name);
            if (String.IsNullOrEmpty(expectedSha)) {
                TryDeleteFile(partPath);
                return new DownloadResult(false, null, null, release.Version, "未找到安装包校验值，已中止更新",
                    release.Repo, release.ReleaseId, release.ExeAsset.Id, usedToken);
            }

            // Reuse already-verified installer if present.
            string existingSha;
            if (VerifyFileIntegrity(finalPath, release.ExeAsset.Size, expectedSha, out existingSha)) {
                long finalSize = new FileInfo(finalPath).Length;
                if (onProgress != null) onProgress(finalSize, finalSize);
                return new DownloadResult(true, finalPath, existingSha, release.Version,
                    "新版 " + release.Version + " 已校验就绪",
                    release.Repo, release.ReleaseId, release.ExeAsset.Id, usedToken);
            }

            // Promote an already-complete valid .part file if SHA256 and PE header match.
            string existingPartSha;
            if (VerifyFileIntegrity(partPath, release.ExeAsset.Size, expectedSha, out existingPartSha)) {
                if (File.Exists(finalPath)) {
                    try { File.Replace(partPath, finalPath, null); }
                    catch (IOException) {
                        File.Delete(finalPath);
                        File.Move(partPath, finalPath);
                    }
                } else {
                    File.Move(partPath, finalPath);
                }
                long finalSize = new FileInfo(finalPath).Length;
                if (onProgress != null) onProgress(finalSize, finalSize);
                return new DownloadResult(true, finalPath, existingPartSha, release.Version,
                    "新版 " + release.Version + " 已校验就绪",
                    release.Repo, release.ReleaseId, release.ExeAsset.Id, usedToken);
            }

            // 2. Download installer .part with strict 206 Range resume and up to 3 transient retries.
            long verifiedExpectedSize;
            DownloadInstallerPart(release.ExeAsset, token, partPath, onProgress, cancel, allowLoopbackHttp, retryDelayMs, out verifiedExpectedSize);

            // 3. Mandatory full verification (size + PE MZ header + SHA256). No bypass allowed.
            long requiredSize = release.ExeAsset.Size > 0 ? release.ExeAsset.Size : verifiedExpectedSize;
            string actualSha;
            if (!VerifyFileIntegrity(partPath, requiredSize, expectedSha, out actualSha)) {
                TryDeleteFile(partPath);
                return new DownloadResult(false, null, null, release.Version, "安装包完整性校验失败，已自动删除损坏文件",
                    release.Repo, release.ReleaseId, release.ExeAsset.Id, usedToken);
            }

            // 4. Atomic move into final verified path.
            if (File.Exists(finalPath)) {
                try { File.Replace(partPath, finalPath, null); }
                catch (IOException) {
                    File.Delete(finalPath);
                    File.Move(partPath, finalPath);
                }
            } else {
                File.Move(partPath, finalPath);
            }

            return new DownloadResult(true, finalPath, actualSha, release.Version,
                "新版 " + release.Version + " 已校验就绪",
                release.Repo, release.ReleaseId, release.ExeAsset.Id, usedToken);
        } catch (OperationCanceledException) {
            return new DownloadResult(false, null, null, release.Version, "已取消下载",
                release.Repo, release.ReleaseId, release.ExeAsset.Id, usedToken);
        } catch (Exception error) {
            return new DownloadResult(false, null, null, release.Version, Failure(error, true),
                release.Repo, release.ReleaseId, release.ExeAsset.Id, usedToken);
        }
    }

    static bool TryParseStrictContentRange(string header, long expectedOffset, long expectedTotal, long contentLength, out long rangeTotal) {
        rangeTotal = -1;
        if (String.IsNullOrWhiteSpace(header)) return false;
        Match m = ContentRangeRegex.Match(header.Trim());
        if (!m.Success) return false;
        long start, end, total;
        if (!Int64.TryParse(m.Groups[1].Value, System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture, out start)
            || !Int64.TryParse(m.Groups[2].Value, System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture, out end)
            || !Int64.TryParse(m.Groups[3].Value, System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture, out total))
            return false;
        if (start != expectedOffset || end < start || total <= end) return false;
        if (expectedTotal > 0 && total != expectedTotal) return false;
        if (contentLength >= 0 && contentLength != (end - start + 1)) return false;
        rangeTotal = total;
        return true;
    }

    static void DownloadInstallerPart(ReleaseAssetInfo asset, string token, string partPath,
                                      Action<long, long> onProgress, CancellationToken cancel,
                                      bool allowLoopbackHttp, int retryDelayMs, out long verifiedExpectedSize) {
        long expectedSize = asset.Size;
        verifiedExpectedSize = expectedSize;
        if (File.Exists(partPath)) {
            long existingLen = new FileInfo(partPath).Length;
            if (expectedSize > 0 && existingLen == expectedSize) {
                if (onProgress != null) onProgress(existingLen, expectedSize);
                return;
            }
            if (expectedSize > 0 && existingLen > expectedSize)
                TryDeleteFile(partPath);
        }

        bool resetFromZeroDone = false;
        Exception last = null;
        for (int attempt = 0; attempt <= MaxTransientRetries; attempt++) {
            cancel.ThrowIfCancellationRequested();
            try {
                long offset = File.Exists(partPath) ? new FileInfo(partPath).Length : 0;
                if (expectedSize > 0 && offset > expectedSize) {
                    TryDeleteFile(partPath);
                    offset = 0;
                }
                if (expectedSize > 0 && offset == expectedSize) {
                    if (onProgress != null) onProgress(offset, expectedSize);
                    return;
                }

                HttpWebResponse response;
                if (asset.IsDirectWebUrl) {
                    Uri directUri = ValidateEndpointUri(asset.ApiUrl, allowLoopbackHttp);
                    response = OpenPublicDownloadResponse(directUri, offset, 30000, allowLoopbackHttp, 5, 416);
                } else {
                    Uri location = ResolveAssetRedirect(asset.ApiUrl, token, allowLoopbackHttp, 15000);
                    var dl = CreateSignedDownloadRequest(location, offset, 30000);
                    response = GetResponseAllowingStatus(dl, 416);
                }
                using (response) {
                    int status = (int)response.StatusCode;
                    if (status == 416) {
                        TryDeleteFile(partPath);
                        if (!resetFromZeroDone) {
                            resetFromZeroDone = true;
                            WaitRetryDelay(retryDelayMs, cancel);
                            continue;
                        }
                        throw new InvalidDataException("Range not satisfiable");
                    }
                    bool append = false;
                    long parsedRangeTotal = -1;
                    if (status == 206) {
                        string contentRange = response.Headers["Content-Range"];
                        if (offset <= 0 || !TryParseStrictContentRange(contentRange, offset, expectedSize, response.ContentLength, out parsedRangeTotal)) {
                            TryDeleteFile(partPath);
                            if (!resetFromZeroDone) {
                                resetFromZeroDone = true;
                                WaitRetryDelay(retryDelayMs, cancel);
                                continue;
                            }
                            throw new InvalidDataException("Invalid Content-Range header");
                        }
                        append = true;
                    } else if (status == 200) {
                        offset = 0;
                        append = false;
                    } else {
                        throw new InvalidDataException("Unexpected download status HTTP " + status);
                    }

                    long total = expectedSize > 0
                        ? expectedSize
                        : (parsedRangeTotal > 0 ? parsedRangeTotal : (response.ContentLength > 0 ? offset + response.ContentLength : -1));
                    long bytesRead = offset;
                    if (onProgress != null) onProgress(bytesRead, total);

                    using (var input = response.GetResponseStream()) {
                        if (input == null) throw new IOException("Empty download stream");
                        using (var output = new FileStream(partPath, append ? FileMode.OpenOrCreate : FileMode.Create, FileAccess.Write, FileShare.None)) {
                            if (append) {
                                output.Seek(offset, SeekOrigin.Begin);
                                output.SetLength(offset);
                            }
                            byte[] buffer = new byte[65536];
                            long lastReported = bytesRead;
                            int n;
                            while ((n = input.Read(buffer, 0, buffer.Length)) > 0) {
                                cancel.ThrowIfCancellationRequested();
                                output.Write(buffer, 0, n);
                                bytesRead += n;
                                if (onProgress != null && (bytesRead - lastReported >= 131072 || (total > 0 && bytesRead >= total))) {
                                    lastReported = bytesRead;
                                    onProgress(bytesRead, total);
                                }
                            }
                            output.Flush(true);
                        }
                    }
                    if (onProgress != null) onProgress(bytesRead, total > 0 ? total : bytesRead);
                    long targetTotal = expectedSize > 0 ? expectedSize : total;
                    if (targetTotal > 0 && bytesRead != targetTotal)
                        throw new IOException("Download truncated before completion");
                    verifiedExpectedSize = targetTotal > 0 ? targetTotal : bytesRead;
                    return;
                }
            } catch (Exception ex) {
                if (ex is OperationCanceledException || !IsTransientError(ex) || attempt >= MaxTransientRetries)
                    throw;
                last = ex;
                WaitRetryDelay(retryDelayMs * (attempt + 1), cancel);
            }
        }
        throw last ?? new IOException("Download failed");
    }

    internal static int CleanupOldUpdates(string currentVersionLabel, string updatesDir = null) {
        Version current = Program.ParseAppVersion(currentVersionLabel);
        if (current == null) return 0;
        string dir = String.IsNullOrWhiteSpace(updatesDir) ? DefaultUpdatesDir() : updatesDir;
        if (!Directory.Exists(dir)) return 0;
        int removed = 0;
        try {
            var folder = new DirectoryInfo(dir);
            if ((folder.Attributes & FileAttributes.ReparsePoint) != 0) return 0;
            foreach (var file in folder.GetFiles()) {
                try {
                    if ((file.Attributes & FileAttributes.ReparsePoint) != 0) continue;
                    Match m = UpdateFileRegex.Match(file.Name);
                    if (!m.Success) continue;
                    Version fileVer;
                    if (!Version.TryParse(m.Groups[1].Value, out fileVer)) continue;
                    if (fileVer <= current) {
                        file.Delete();
                        removed++;
                    }
                } catch (IOException) { }
                  catch (UnauthorizedAccessException) { }
            }
        } catch (IOException) { }
          catch (UnauthorizedAccessException) { }
        return removed;
    }

    internal static bool IsMatchActive(bool gamePresent, string statesJsonlPath, double nowUnix, double minWallUnix = 0) {
        if (gamePresent) return true;
        if (String.IsNullOrWhiteSpace(statesJsonlPath) || !File.Exists(statesJsonlPath)) return false;
        try {
            using (var stream = new FileStream(statesJsonlPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
                if (stream.Length <= 0) return false;
                stream.Seek(Math.Max(0, stream.Length - 16384), SeekOrigin.Begin);
                using (var reader = new StreamReader(stream, Encoding.UTF8)) {
                    string all = reader.ReadToEnd().TrimEnd();
                    if (all.Length == 0) return false;
                    int last = all.LastIndexOf('\n');
                    string line = last < 0 ? all : all.Substring(last + 1);
                    using (var memory = new MemoryStream(Encoding.UTF8.GetBytes(line))) {
                        var state = (GameState)new DataContractJsonSerializer(typeof(GameState)).ReadObject(memory);
                        if (state == null || String.IsNullOrWhiteSpace(state.state)) return false;
                        if (state.wall < minWallUnix || nowUnix < state.wall || nowUnix - state.wall >= 30)
                            return false;
                        return state.state == "champ_select"
                            || state.state == "loading"
                            || state.state == "waiting"
                            || state.state == "in_game"
                            || state.state == "death";
                    }
                }
            }
        } catch (IOException) {
            return false;
        } catch (UnauthorizedAccessException) {
            return false;
        } catch (SerializationException) {
            return false;
        }
    }

    internal static bool TryFetchLatestReleaseViaWeb(string repo, string webBaseUrl, bool allowLoopbackHttp,
                                                     out ReleaseInfo release, out bool noPublishedRelease) {
        release = null;
        noPublishedRelease = false;
        if (!IsValidRepo(repo)) return false;
        string trimmedRepo = repo.Trim();
        string baseUrl = String.IsNullOrWhiteSpace(webBaseUrl) ? DefaultWebBase : webBaseUrl.Trim().TrimEnd('/');
        try {
            Uri latestUri = ValidateEndpointUri(baseUrl + "/" + trimmedRepo + "/releases/latest", allowLoopbackHttp);
            EnsureTls12();
            var request = (HttpWebRequest)WebRequest.Create(latestUri);
            request.Method = "GET";
            request.UserAgent = UserAgent;
            request.AllowAutoRedirect = false;
            request.Timeout = request.ReadWriteTimeout = 10000;
            request.CachePolicy = new System.Net.Cache.RequestCachePolicy(System.Net.Cache.RequestCacheLevel.NoCacheNoStore);
            using (var response = GetResponseAllowingStatus(request, 301, 302, 303, 307, 308)) {
                int code = (int)response.StatusCode;
                if (code != 301 && code != 302 && code != 303 && code != 307 && code != 308)
                    return false;
                string location = response.Headers["Location"];
                if (String.IsNullOrWhiteSpace(location)) return false;
                Uri resolved;
                if (!Uri.TryCreate(latestUri, location.Trim(), out resolved)) return false;
                resolved = ValidateEndpointUri(resolved.AbsoluteUri, allowLoopbackHttp);
                if (!String.Equals(resolved.Host, latestUri.Host, StringComparison.OrdinalIgnoreCase))
                    return false;
                string path = resolved.AbsolutePath.TrimEnd('/');
                string releasesPath = "/" + trimmedRepo + "/releases";
                if (String.Equals(path, releasesPath, StringComparison.OrdinalIgnoreCase)) {
                    noPublishedRelease = true;
                    return true;
                }
                string tagPrefix = releasesPath + "/tag/";
                if (!path.StartsWith(tagPrefix, StringComparison.OrdinalIgnoreCase))
                    return false;
                string rawTag = path.Substring(tagPrefix.Length);
                if (String.IsNullOrWhiteSpace(rawTag) || rawTag.IndexOf('/') >= 0)
                    return false;
                string tag = Uri.UnescapeDataString(rawTag).Trim();
                Version version = ParseTagVersion(tag);
                if (version == null) return false;
                string exeName = "HextechAssistant-" + version + ".exe";
                string downloadPrefix = baseUrl + "/" + trimmedRepo + "/releases/download/" + Uri.EscapeDataString(tag) + "/";
                string shaUrl = downloadPrefix + "SHA256SUMS.txt";
                string exeUrl = downloadPrefix + Uri.EscapeDataString(exeName);
                ValidateEndpointUri(shaUrl, allowLoopbackHttp);
                ValidateEndpointUri(exeUrl, allowLoopbackHttp);
                release = new ReleaseInfo(
                    version,
                    tag,
                    new ReleaseAssetInfo(exeName, exeUrl, 0, 0, true),
                    new ReleaseAssetInfo("SHA256SUMS.txt", shaUrl, 0, 0, true),
                    trimmedRepo,
                    0,
                    true);
                return true;
            }
        } catch (WebException) {
            return false;
        } catch (InvalidDataException) {
            return false;
        } catch (IOException) {
            return false;
        }
    }

    internal static ReleaseInfo FetchLatestRelease(string repo, string token, string apiBaseUrl = null, bool allowLoopbackHttp = false) {
        if (!IsValidRepo(repo)) throw new InvalidDataException("Invalid repository");
        string baseUrl = String.IsNullOrWhiteSpace(apiBaseUrl) ? DefaultApiBase : apiBaseUrl.Trim().TrimEnd('/');
        Uri address = ValidateEndpointUri(baseUrl + "/repos/" + repo.Trim() + "/releases/latest", allowLoopbackHttp);
        var request = CreateApiRequest(address, token, "application/vnd.github+json", 10000);
        using (var response = (HttpWebResponse)request.GetResponse()) {
            if (response.StatusCode != HttpStatusCode.OK) throw new InvalidDataException("Unexpected HTTP status");
            using (var stream = response.GetResponseStream()) {
                if (stream == null) throw new InvalidDataException("Empty response stream");
                ReleaseInfo parsed = ParseReleaseJson(stream, allowLoopbackHttp);
                return parsed == null ? null : parsed.WithRepo(repo);
            }
        }
    }

    internal static Result Compare(Version current, Version linked, ReleaseInfo published) {
        Version publishedVersion = published == null ? null : published.Version;
        if (publishedVersion != null && publishedVersion > current && (linked == null || publishedVersion > linked))
            return new Result("发现新版 " + publishedVersion, publishedVersion, published);
        if (linked != null && linked > current)
            return new Result("本机已有新版 " + linked + "，退出后从开始菜单重新打开");
        if (publishedVersion == null)
            return new Result("当前暂无已发布的正式版本");
        return new Result(current == publishedVersion
            ? current + " 已是最新版"
            : "当前版本 " + current + " 高于发布版 " + publishedVersion);
    }

    internal static Result Compare(Version current, Version linked, Version published) {
        return Compare(current, linked, published == null ? null : new ReleaseInfo(published, "v" + published, null, null));
    }

    internal static string Describe(Version current, Version linked, Version published) {
        return Compare(current, linked, published).Message;
    }

    internal static string Failure(Exception error, bool downloading = false) {
        if (error is IncompleteReleaseException) return error.Message;
        var web = error as WebException;
        if (web != null) {
            using (var response = web.Response as HttpWebResponse) {
                if (response != null) {
                    int code = (int)response.StatusCode;
                    if (code == 401) return "GitHub 口令无效或已过期（HTTP 401）";
                    if (code == 403) {
                        string retryAfter = response.Headers["Retry-After"];
                        string remaining = response.Headers["X-RateLimit-Remaining"];
                        if (!String.IsNullOrWhiteSpace(retryAfter)
                            || String.Equals(remaining != null ? remaining.Trim() : null, "0", StringComparison.Ordinal)) {
                            return "GitHub 请求受限，请稍后再试（HTTP 403 限流）";
                        }
                        if (downloading) {
                            return "下载被拒绝，可能是签名链接失效或口令缺少下载权限（HTTP 403）";
                        }
                        return "GitHub 口令无效或缺少仓库读取权限（HTTP 403）";
                    }
                    if (code == 404) return "未找到更新仓库、无权访问或暂无已发布版本";
                    if (code == 429) return "请求受限，请稍后再试";
                    return (downloading ? "下载更新失败" : "读取更新信息失败") + "（HTTP " + code + "）";
                }
            }
            if (web.Status == WebExceptionStatus.Timeout)
                return downloading ? "下载超时，请稍后重试" : "检查超时，请稍后重试";
            if (web.Status == WebExceptionStatus.SecureChannelFailure || web.Status == WebExceptionStatus.TrustFailure)
                return "GitHub 安全连接失败";
            return "无法连接 GitHub，请检查网络";
        }
        if (error is UnauthorizedAccessException)
            return "更新目录无写入权限，请检查目录权限或更换路径";
        if (error is DirectoryNotFoundException || error is DriveNotFoundException)
            return "更新目录所在磁盘不可用，请检查存储设备";
        if (error is PathTooLongException)
            return "更新目录路径过长，无法写入";
        if (error is InvalidDataException || error is SerializationException)
            return downloading ? "安装包响应异常，请稍后重试" : "更新清单格式异常";
        if (error is IOException) {
            int win32 = error.HResult & 0xFFFF;
            if (win32 == 183 || win32 == 80)
                return "更新目录路径已被同名文件占用，无法创建目录";
            if (win32 == 112 || win32 == 39)
                return "磁盘空间不足，无法下载更新";
            if (win32 == 5)
                return "更新目录无写入权限，请检查目录权限";
            return downloading ? "更新文件读写失败，请检查磁盘状态后重试" : "读取更新信息失败，请稍后重试";
        }
        return downloading ? "下载失败，请稍后重试" : "检查失败，请稍后重试";
    }

    internal static Result Inspect(string label, bool manual = true, string configPath = null,
                                   string apiBaseUrl = null, bool allowLoopbackHttp = false,
                                   Version linkedOverride = null) {
        return InspectWithBases(label, manual, configPath, null, apiBaseUrl, allowLoopbackHttp, linkedOverride);
    }

    internal static Result InspectWithBases(string label, bool manual, string configPath,
                                            string webBaseUrl, string apiBaseUrl,
                                            bool allowLoopbackHttp, Version linkedOverride) {
        Version current = Program.ParseAppVersion(label);
        if (current == null) return new Result("预览版暂不支持检查更新");
        UpdaterConfig config = LoadConfig(configPath);
        if (!manual && !config.AutoCheck)
            return new Result("已关闭启动自动检查", skippedNoToken: true);
        string token = config.ReadToken();
        Version linked = linkedOverride;
        if (linked == null && String.IsNullOrWhiteSpace(configPath) && String.IsNullOrWhiteSpace(apiBaseUrl) && String.IsNullOrWhiteSpace(webBaseUrl)) {
            try { linked = LeagueAutoStart.LinkedVersion(); }
            catch (Exception) { /* A missing or inaccessible linkage must not prevent online checks. */ }
        }
        try {
            string repo = config.EffectiveRepo;
            bool tryWebPrimary = String.IsNullOrWhiteSpace(token)
                && (!String.IsNullOrWhiteSpace(webBaseUrl) || String.IsNullOrWhiteSpace(apiBaseUrl));
            if (tryWebPrimary) {
                ReleaseInfo webRelease;
                bool noPublished;
                if (TryFetchLatestReleaseViaWeb(repo, webBaseUrl ?? DefaultWebBase, allowLoopbackHttp, out webRelease, out noPublished)) {
                    return Compare(current, linked, noPublished ? null : webRelease);
                }
            }
            ReleaseInfo published = FetchLatestRelease(repo, token, apiBaseUrl, allowLoopbackHttp);
            return Compare(current, linked, published);
        } catch (Exception error) {
            if (linked != null && linked > current) return Compare(current, linked, (ReleaseInfo)null);
            return new Result(Failure(error, false), isError: true);
        }
    }

    internal static string Check(string label) { return Inspect(label, true).Message; }

    static void TryDeleteFile(string path) {
        if (String.IsNullOrWhiteSpace(path)) return;
        try { if (File.Exists(path)) File.Delete(path); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}
