using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;

// Windows-only child ownership; no service installation, global configuration or elevated rights.
public sealed class TemplateProcessJob : IDisposable
{
    private IntPtr job;
    private IntPtr process;
    private uint processId;
    [StructLayout(LayoutKind.Sequential)] private struct IO_COUNTERS {
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
    }
    [StructLayout(LayoutKind.Sequential)] private struct BASIC_LIMIT {
        public long PerProcessUserTimeLimit, PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
    }
    [StructLayout(LayoutKind.Sequential)] private struct EXTENDED_LIMIT {
        public BASIC_LIMIT BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
    }
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)] private struct STARTUPINFO {
        public uint cb;
        public string lpReserved, lpDesktop, lpTitle;
        public uint dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public ushort wShowWindow, cbReserved2;
        public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }
    [StructLayout(LayoutKind.Sequential)] private struct PROCESS_INFORMATION {
        public IntPtr hProcess, hThread;
        public uint dwProcessId, dwThreadId;
    }
    [StructLayout(LayoutKind.Sequential)] private struct SECURITY_ATTRIBUTES {
        public int nLength;
        public IntPtr lpSecurityDescriptor;
        public int bInheritHandle;
    }
    [StructLayout(LayoutKind.Sequential)] private struct ACCOUNTING {
        public long TotalUserTime, TotalKernelTime, ThisPeriodTotalUserTime, ThisPeriodTotalKernelTime;
        public uint TotalPageFaultCount, TotalProcesses, ActiveProcesses, TotalTerminatedProcesses;
    }
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] private static extern IntPtr CreateJobObject(IntPtr attrs, string name);
    [DllImport("kernel32.dll", SetLastError=true)] private static extern bool SetInformationJobObject(IntPtr job, int cls, ref EXTENDED_LIMIT info, uint size);
    [DllImport("kernel32.dll", SetLastError=true)] private static extern bool QueryInformationJobObject(IntPtr job, int cls, ref ACCOUNTING info, uint size, IntPtr returned);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] private static extern bool CreateProcess(string file, StringBuilder command, IntPtr pa, IntPtr ta, bool inherit, uint flags, IntPtr env, string cwd, ref STARTUPINFO startup, out PROCESS_INFORMATION result);
    [DllImport("kernel32.dll", SetLastError=true)] private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError=true)] private static extern uint ResumeThread(IntPtr thread);
    [DllImport("kernel32.dll", SetLastError=true)] private static extern bool TerminateProcess(IntPtr process, uint exitCode);
    [DllImport("kernel32.dll", SetLastError=true)] private static extern bool TerminateJobObject(IntPtr job, uint exitCode);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] private static extern IntPtr CreateFile(string file, uint access, uint share, ref SECURITY_ATTRIBUTES attrs, uint creation, uint flags, IntPtr template);
    [DllImport("kernel32.dll")] private static extern bool AttachConsole(uint id);
    [DllImport("kernel32.dll")] private static extern bool FreeConsole();
    [DllImport("kernel32.dll")] private static extern bool SetConsoleCtrlHandler(IntPtr handler, bool add);
    [DllImport("kernel32.dll")] private static extern bool GenerateConsoleCtrlEvent(uint evt, uint group);

    private static Exception Error() { return new Win32Exception(Marshal.GetLastWin32Error()); }
    private static string Quote(string value) {
        // CommandLineToArgvW quoting, including empty strings and trailing backslashes.
        var text = new StringBuilder("\""); int slashes = 0;
        foreach (char c in value) {
            if (c == '\\') { slashes++; continue; }
            if (c == '"') text.Append('\\', slashes * 2 + 1);
            else text.Append('\\', slashes);
            text.Append(c); slashes = 0;
        }
        text.Append('\\', slashes * 2); return text.Append('"').ToString();
    }
    public void Start(string file, string[] args, string cwd, string log) {
        job = CreateJobObject(IntPtr.Zero, null); if (job == IntPtr.Zero) throw Error();
        var limits = new EXTENDED_LIMIT(); limits.BasicLimitInformation.LimitFlags = 0x2000; // KILL_ON_JOB_CLOSE
        if (!SetInformationJobObject(job, 9, ref limits, (uint)Marshal.SizeOf(limits))) throw Error();
        var attrs = new SECURITY_ATTRIBUTES { nLength = Marshal.SizeOf(typeof(SECURITY_ATTRIBUTES)), bInheritHandle = 1 };
        IntPtr output = CreateFile(log, 0x4, 7, ref attrs, 4, 0x80, IntPtr.Zero); // append only
        if (output == new IntPtr(-1)) throw Error();
        IntPtr input = CreateFile("NUL", 0x80000000, 7, ref attrs, 3, 0x80, IntPtr.Zero);
        var startup = new STARTUPINFO { cb=(uint)Marshal.SizeOf(typeof(STARTUPINFO)), dwFlags=0x101,
            wShowWindow=0, hStdInput=input, hStdOutput=output, hStdError=output };
        var command = new StringBuilder(Quote(file)); foreach (string arg in args) command.Append(' ').Append(Quote(arg));
        PROCESS_INFORMATION child;
        try {
            // Suspend before assigning ownership, so a fast child cannot escape the job.
            if (!CreateProcess(file, command, IntPtr.Zero, IntPtr.Zero, true, 0x14 | 0x200, IntPtr.Zero, cwd, ref startup, out child)) throw Error();
        } finally { CloseHandle(output); CloseHandle(input); }
        process = child.hProcess; processId = child.dwProcessId;
        try {
            if (!AssignProcessToJobObject(job, process)) { TerminateProcess(process, 1); throw Error(); }
            if (ResumeThread(child.hThread) == uint.MaxValue) throw Error();
        } finally { CloseHandle(child.hThread); }
    }
    public bool IsRunning() {
        var info = new ACCOUNTING();
        if (!QueryInformationJobObject(job, 1, ref info, (uint)Marshal.SizeOf(info), IntPtr.Zero)) throw Error();
        return info.ActiveProcesses > 0;
    }
    public void Stop(int waitMs = 4000) {
        if (waitMs < 0) throw new ArgumentOutOfRangeException("waitMs");
        // Best effort CTRL_BREAK to this launch's own console/process group, then bounded cleanup.
        FreeConsole();
        if (AttachConsole(processId)) {
            SetConsoleCtrlHandler(IntPtr.Zero, true);
            GenerateConsoleCtrlEvent(1, processId);
            System.Threading.Thread.Sleep(100);
            FreeConsole();
        }
        var watch = System.Diagnostics.Stopwatch.StartNew();
        while (watch.ElapsedMilliseconds < waitMs && IsRunning()) {
            int remaining = (int)Math.Min(100, waitMs - watch.ElapsedMilliseconds);
            if (remaining <= 0) break;
            System.Threading.Thread.Sleep(remaining);
        }
        if (IsRunning() && !TerminateJobObject(job, 1)) throw Error();
        for (int i = 0; i < 30 && IsRunning(); i++) System.Threading.Thread.Sleep(100);
        if (IsRunning()) throw new InvalidOperationException("Owned job did not stop");
    }
    public void Dispose() {
        if (job != IntPtr.Zero) { CloseHandle(job); job = IntPtr.Zero; }
        if (process != IntPtr.Zero) { CloseHandle(process); process = IntPtr.Zero; }
    }
}
