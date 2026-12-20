// Per-user, visible in Task Manager. No overlay or game code runs in this process.
#define WIN32_LEAN_AND_MEAN
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <tlhelp32.h>

namespace {
constexpr DWORD interval = 2000;
constexpr wchar_t stopName[] = L"Local\\LOLHextechAssistant.LeagueLink.Stop.v2";
constexpr wchar_t guardName[] = L"Local\\LOLHextechAssistant.LeagueLink.v2";
constexpr wchar_t desktopName[] = L"Local\\LOLHextechAssistant.Desktop.v1";
constexpr wchar_t managedName[] = L"Local\\LOLHextechAssistant.LeagueManaged.v1";
constexpr wchar_t prefKey[] = L"Software\\LOLHextechAssistant\\LeagueIntegration";
constexpr wchar_t program[] = L"海克斯符文助手.exe";
constexpr wchar_t client[] = L"LeagueClient.exe";
wchar_t self[32768], target[32768], folder[32768], actual[32768], known[32768];

struct Handle {
    HANDLE value;
    explicit Handle(HANDLE h) : value(h) {}
    Handle(const Handle&) = delete;
    ~Handle() { if (value && value != INVALID_HANDLE_VALUE) CloseHandle(value); }
};

bool same(const wchar_t* a, const wchar_t* b) {
    return CompareStringOrdinal(a,-1,b,-1,TRUE)==CSTR_EQUAL;
}
bool setting(const wchar_t* name, wchar_t* buf) {
    DWORD bytes = sizeof(known);
    return RegGetValueW(HKEY_CURRENT_USER, prefKey, name, RRF_RT_REG_SZ, nullptr, buf, &bytes)==ERROR_SUCCESS && *buf;
}
bool enabled() {
    DWORD value=0, bytes=sizeof(value);
    return RegGetValueW(HKEY_CURRENT_USER,prefKey,L"LaunchWithLeague",RRF_RT_REG_DWORD,nullptr,&value,&bytes)==ERROR_SUCCESS
        && value==1 && setting(L"LinkExecutable",known) && same(known,self);
}
bool present(const wchar_t* name) {
    Handle mutex(OpenMutexW(SYNCHRONIZE,FALSE,name));
    return mutex.value || GetLastError()==ERROR_ACCESS_DENIED;
}
bool prepare() {
    DWORD len=GetModuleFileNameW(nullptr,self,_countof(self));
    if (!len || len>=_countof(self)) return false;
    while (len && self[len-1]!=L'\\') --len;
    if (!len || len+_countof(program)>_countof(target)) return false;
    lstrcpynW(folder,self,len+1);
    lstrcpyW(target,folder);
    lstrcatW(target,program);
    return GetFileAttributesW(target)!=INVALID_FILE_ATTRIBUTES;
}
bool launch(DWORD pid) {
    if (present(desktopName) && !present(managedName)) return true;
    wchar_t args[96]=L"\"海克斯符文助手.exe\" --league-client ";
    wchar_t digits[12];
    int n=0;
    do { digits[n++]=wchar_t('0'+pid%10); pid/=10; } while(pid);
    int j=lstrlenW(args);
    while(n>0) args[j++]=digits[--n];
    args[j]=0;
    STARTUPINFOW si={};
    si.cb=sizeof(si);
    PROCESS_INFORMATION p={};
    // Always launch the installed sibling using its absolute path, never a path
    // supplied by a client process, registry value or command line.
    if(!CreateProcessW(target,args,nullptr,nullptr,FALSE,0,nullptr,folder,&si,&p)) return false;
    CloseHandle(p.hThread);
    CloseHandle(p.hProcess);
    return true;
}
HANDLE findClient(DWORD session,DWORD &pid) {
    Handle snapshot(CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS,0));
    if(snapshot.value==INVALID_HANDLE_VALUE) return nullptr;
    PROCESSENTRY32W entry;
    entry.dwSize=sizeof(entry);
    if(!Process32FirstW(snapshot.value,&entry)) return nullptr;
    do {
        if(!same(entry.szExeFile,client)) continue;
        DWORD owner;
        if(!ProcessIdToSessionId(entry.th32ProcessID,&owner) || owner!=session) continue;
        HANDLE h=OpenProcess(SYNCHRONIZE|PROCESS_QUERY_LIMITED_INFORMATION,FALSE,entry.th32ProcessID);
        if(!h) continue;
        DWORD size=_countof(actual);
        if(QueryFullProcessImageNameW(h,0,actual,&size) && WaitForSingleObject(h,0)==WAIT_TIMEOUT) {
            // A moved installation is revalidated by the desktop before startup.
            if(!setting(L"LinkClientImage",known) || same(actual,known) ||
               GetFileAttributesW(known)==INVALID_FILE_ATTRIBUTES) {
                pid=entry.th32ProcessID;
                return h;
            }
        }
        CloseHandle(h);
    } while(Process32NextW(snapshot.value,&entry));
    return nullptr;
}
}

int WINAPI wWinMain(HINSTANCE,HINSTANCE,LPWSTR,int) {
    if(!prepare() || !enabled()) return 0;
    Handle guard(CreateMutexW(nullptr,FALSE,guardName));
    if(!guard.value) return 1;
    if(GetLastError()==ERROR_ALREADY_EXISTS) return 0;
    Handle stop(CreateEventW(nullptr,TRUE,FALSE,stopName));
    DWORD session;
    if(!stop.value || !ProcessIdToSessionId(GetCurrentProcessId(),&session)) return 1;
    while(WaitForSingleObject(stop.value,0)==WAIT_TIMEOUT) {
        DWORD pid=0;
        Handle bound(findClient(session,pid));
        if(!bound.value) {
            if(WaitForSingleObject(stop.value,interval)!=WAIT_TIMEOUT) break;
            continue;
        }
        HANDLE wait[]={stop.value,bound.value};
        if(!enabled()) break;
        if(WaitForMultipleObjects(2,wait,FALSE,0)!=WAIT_TIMEOUT) continue;
        if(!launch(pid)) return 1;
        // Same session, same client. A user who exits the assistant is left alone.
        const DWORD result=WaitForMultipleObjects(2,wait,FALSE,INFINITE);
        if(result==WAIT_OBJECT_0) break;
        if(result!=WAIT_OBJECT_0+1) return 1;
    }
    return 0;
}
