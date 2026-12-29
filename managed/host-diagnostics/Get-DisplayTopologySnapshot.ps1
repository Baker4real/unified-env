#Requires -Version 7.5
<#
.SYNOPSIS
Read-only Windows display topology, PnP surprise-removal, power-policy, and HDMI audio hijack snapshot.
.DESCRIPTION
Aggregates Windows CCD active/available paths (with active signal resolution at DISPLAYCONFIG_VIDEO_SIGNAL_INFO
offset 24/28, RGB/YCbCr encoding, bpc, and HDR state), PnP Display/Monitor arrival/removal timestamps,
recent Kernel-PnP 1010 / Display 4107 / Kernel-Power 566 transitions, active powercfg VIDEOIDLE/STANDBYIDLE/ASPM,
default render audio endpoint (via PKEY_Device_FriendlyName ,2), and virtual-display process/service status into
one bounded UTF-8 JSON document without modifying system state.
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 168)][int]$Hours = 24,
    [ValidateRange(1, 100)][int]$MaxEvents = 25,
    [switch]$SkipEvents,
    [string]$FixtureJsonPathForTest = ''
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

function ConvertTo-DisplaySummary {
    param(
        [object[]]$ActivePaths,
        [object[]]$PnpRemovals,
        [object]$AudioState
    )
    $paths = @($ActivePaths | Where-Object { $null -ne $_ })
    $virtualActive = @($paths | Where-Object {
        $tech = [string]($_.PSObject.Properties['tech']?.Value)
        $adp = [string]($_.PSObject.Properties['adapterPath']?.Value)
        $mon = [string]($_.PSObject.Properties['monitorPath']?.Value)
        ($tech -in @('INDIRECT_WIRED', 'INDIRECT_VIRTUAL')) -or
        ($adp -imatch 'ROOT#DISPLAY|GameViewer|IddSample|VirtualDisplay') -or
        ($mon -imatch '1&15ecd195&0')
    })
    $physicalActive = @($paths | Where-Object {
        $tech = [string]($_.PSObject.Properties['tech']?.Value)
        $adp = [string]($_.PSObject.Properties['adapterPath']?.Value)
        $mon = [string]($_.PSObject.Properties['monitorPath']?.Value)
        -not (
            ($tech -in @('INDIRECT_WIRED', 'INDIRECT_VIRTUAL')) -or
            ($adp -imatch 'ROOT#DISPLAY|GameViewer|IddSample|VirtualDisplay') -or
            ($mon -imatch '1&15ecd195&0')
        )
    })

    $removals = @($PnpRemovals | Where-Object { $null -ne $_ })
    $physicalRemovals = @($removals | Where-Object {
        $msg = [string]($_.PSObject.Properties['message']?.Value)
        ($msg -imatch 'DISPLAY\\') -and ($msg -inotmatch '1&15ecd195&0|ROOT\\DISPLAY')
    })

    $hdmiActive = @($physicalActive | Where-Object { [string]($_.PSObject.Properties['tech']?.Value) -eq 'HDMI' }).Count -gt 0
    $defIface = if ($null -ne $AudioState) { [string]($AudioState.PSObject.Properties['defaultInterface']?.Value) } else { '' }
    $activeEndpoints = if ($null -ne $AudioState) { @($AudioState.PSObject.Properties['activeRenderEndpoints']?.Value | Where-Object { $null -ne $_ }) } else { @() }
    $nonHdmiAudioCount = @($activeEndpoints | Where-Object {
        $ifc = [string]($_.PSObject.Properties['iface']?.Value)
        $ifc -notmatch '(?i)NVIDIA High Definition Audio|AMD High Definition Audio|Display Audio|HDMI'
    }).Count
    $hdmiAudioHijackSuspected = $hdmiActive -and
        ($defIface -match '(?i)NVIDIA High Definition Audio|AMD High Definition Audio|Display Audio') -and
        ($nonHdmiAudioCount -gt 0)

    return [pscustomobject]@{
        physicalActiveCount = $physicalActive.Count
        virtualActiveCount = $virtualActive.Count
        onlyVirtualActive = ($physicalActive.Count -eq 0 -and $virtualActive.Count -gt 0)
        recentPhysicalSurpriseRemovals = $physicalRemovals.Count
        hdmiAudioHijackSuspected = $hdmiAudioHijackSuspected
    }
}

if (-not [string]::IsNullOrWhiteSpace($FixtureJsonPathForTest)) {
    $fx = [IO.File]::ReadAllText($FixtureJsonPathForTest, $utf8) | ConvertFrom-Json -ErrorAction Stop
    $fxActive = @($fx.PSObject.Properties['activePaths']?.Value)
    $fxRemovals = @($fx.PSObject.Properties['pnpSurpriseRemovals']?.Value)
    $fxAudio = $fx.PSObject.Properties['audio']?.Value
    $summary = ConvertTo-DisplaySummary -ActivePaths $fxActive -PnpRemovals $fxRemovals -AudioState $fxAudio
    $out = [pscustomobject]@{
        schemaVersion = 1
        status = 'complete'
        mode = 'fixture'
        capturedAt = (Get-Date).ToString('o')
        hoursWindow = $Hours
        activePaths = $fxActive
        availableTargets = @($fx.PSObject.Properties['availableTargets']?.Value)
        displayAdapters = @($fx.PSObject.Properties['displayAdapters']?.Value)
        monitors = @($fx.PSObject.Properties['monitors']?.Value)
        recentEvents = [pscustomobject]@{
            pnpSurpriseRemovals = [pscustomobject]@{ status = 'fixture'; count = $fxRemovals.Count; items = $fxRemovals }
            displayConfigCalls = [pscustomobject]@{ status = 'fixture'; count = 0; items = @() }
            kernelPowerTransitions = [pscustomobject]@{ status = 'fixture'; count = 0; items = @() }
        }
        powerPolicy = $fx.PSObject.Properties['powerPolicy']?.Value
        audio = $fxAudio
        virtualDisplaySummary = $fx.PSObject.Properties['virtualDisplaySummary']?.Value
        diagnostics = $summary
    }
    $out | ConvertTo-Json -Depth 8 -Compress
    $global:LASTEXITCODE = 0
    return
}

if (-not ([System.Management.Automation.PSTypeName]'DisplayTopologyNative').Type) {
    $csharp = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

public static class DisplayTopologyNative
{
    public const uint QDC_ALL_PATHS = 0x00000001;
    public const uint QDC_ONLY_ACTIVE_PATHS = 0x00000002;
    public const uint DISPLAYCONFIG_PATH_ACTIVE = 0x00000001;

    public const int DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1;
    public const int DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME = 2;
    public const int DISPLAYCONFIG_DEVICE_INFO_GET_ADAPTER_NAME = 4;
    public const int DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9;

    public const uint DISPLAYCONFIG_MODE_INFO_TYPE_SOURCE = 1;
    public const uint DISPLAYCONFIG_MODE_INFO_TYPE_TARGET = 2;

    [StructLayout(LayoutKind.Sequential)]
    public struct LUID { public uint LowPart; public int HighPart; }

    [StructLayout(LayoutKind.Sequential)]
    public struct RATIONAL { public uint Numerator; public uint Denominator; }

    [StructLayout(LayoutKind.Sequential)]
    public struct PATH_SOURCE_INFO { public LUID adapterId; public uint id; public uint modeInfoIdx; public uint statusFlags; }

    [StructLayout(LayoutKind.Sequential)]
    public struct PATH_TARGET_INFO
    {
        public LUID adapterId; public uint id; public uint modeInfoIdx;
        public uint outputTechnology; public uint rotation; public uint scaling;
        public RATIONAL refreshRate; public uint scanLineOrdering;
        [MarshalAs(UnmanagedType.Bool)] public bool targetAvailable;
        public uint statusFlags;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct PATH_INFO { public PATH_SOURCE_INFO sourceInfo; public PATH_TARGET_INFO targetInfo; public uint flags; }

    [StructLayout(LayoutKind.Sequential)]
    public struct MODE_INFO
    {
        public uint infoType; public uint id; public LUID adapterId;
        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 48)] public byte[] raw;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct HEADER { public int type; public uint size; public LUID adapterId; public uint id; }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct SOURCE_NAME { public HEADER header; [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string gdiName; }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct TARGET_NAME
    {
        public HEADER header; public uint flags; public uint outputTechnology;
        public ushort edidMfg; public ushort edidProd; public uint connectorInstance;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 64)] public string friendlyName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)] public string monitorPath;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct ADAPTER_NAME
    {
        public HEADER header;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)] public string adapterPath;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct ADVANCED_COLOR_INFO
    {
        public HEADER header;
        public uint value;
        public uint colorEncoding;
        public uint bitsPerColorChannel;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct DEVMODEW
    {
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string dmDeviceName;
        public ushort dmSpecVersion; public ushort dmDriverVersion; public ushort dmSize; public ushort dmDriverExtra;
        public uint dmFields;
        public int dmPositionX; public int dmPositionY; public uint dmDisplayOrientation; public uint dmDisplayFixedOutput;
        public short dmColor; public short dmDuplex; public short dmYResolution; public short dmTTOption; public short dmCollate;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string dmFormName;
        public ushort dmLogPixels; public uint dmBitsPerPel; public uint dmPelsWidth; public uint dmPelsHeight;
        public uint dmDisplayFlags; public uint dmDisplayFrequency;
        public uint dmICMMethod; public uint dmICMIntent; public uint dmMediaType; public uint dmDitherType;
        public uint dmReserved1; public uint dmReserved2; public uint dmPanningWidth; public uint dmPanningHeight;
    }

    [DllImport("user32.dll")]
    public static extern int GetDisplayConfigBufferSizes(uint flags, out uint numPaths, out uint numModes);

    [DllImport("user32.dll")]
    public static extern int QueryDisplayConfig(uint flags, ref uint numPaths, [Out] PATH_INFO[] paths, ref uint numModes, [Out] MODE_INFO[] modes, IntPtr topoId);

    [DllImport("user32.dll")]
    public static extern int DisplayConfigGetDeviceInfo(ref SOURCE_NAME req);

    [DllImport("user32.dll")]
    public static extern int DisplayConfigGetDeviceInfo(ref TARGET_NAME req);

    [DllImport("user32.dll")]
    public static extern int DisplayConfigGetDeviceInfo(ref ADAPTER_NAME req);

    [DllImport("user32.dll")]
    public static extern int DisplayConfigGetDeviceInfo(ref ADVANCED_COLOR_INFO req);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern bool EnumDisplaySettingsExW(string deviceName, int modeNum, ref DEVMODEW devMode, uint flags);

    static string TechName(uint t)
    {
        switch (t)
        {
            case 0xFFFFFFFF: return "OTHER";
            case 0: return "HD15_VGA";
            case 4: return "DVI";
            case 5: return "HDMI";
            case 6: return "LVDS";
            case 10: return "DISPLAYPORT_EXTERNAL";
            case 11: return "DISPLAYPORT_EMBEDDED";
            case 15: return "MIRACAST";
            case 16: return "INDIRECT_WIRED";
            case 17: return "INDIRECT_VIRTUAL";
            case 0x80000000: return "INTERNAL";
            default: return "TECH_" + t;
        }
    }

    static string ColorEncodingName(uint c)
    {
        switch (c)
        {
            case 0: return "RGB";
            case 1: return "YCbCr444";
            case 2: return "YCbCr422";
            case 3: return "YCbCr420";
            case 4: return "INTENSITY";
            default: return "ENC_" + c;
        }
    }

    public static object[] QueryPaths(bool onlyActive)
    {
        uint flags = onlyActive ? QDC_ONLY_ACTIVE_PATHS : QDC_ALL_PATHS;
        uint pc = 0, mc = 0;
        int err = GetDisplayConfigBufferSizes(flags, out pc, out mc);
        if (err != 0 || pc == 0) return new object[0];
        var paths = new PATH_INFO[pc];
        var modes = new MODE_INFO[mc];
        err = QueryDisplayConfig(flags, ref pc, paths, ref mc, modes, IntPtr.Zero);
        if (err != 0) return new object[0];

        var list = new List<object>();
        for (int i = 0; i < pc; i++)
        {
            var p = paths[i];
            bool isActive = (p.flags & DISPLAYCONFIG_PATH_ACTIVE) != 0;
            if (!onlyActive && !isActive && !p.targetInfo.targetAvailable) continue;

            var sn = new SOURCE_NAME();
            sn.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME;
            sn.header.size = (uint)Marshal.SizeOf(typeof(SOURCE_NAME));
            sn.header.adapterId = p.sourceInfo.adapterId;
            sn.header.id = p.sourceInfo.id;
            DisplayConfigGetDeviceInfo(ref sn);

            var tn = new TARGET_NAME();
            tn.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME;
            tn.header.size = (uint)Marshal.SizeOf(typeof(TARGET_NAME));
            tn.header.adapterId = p.targetInfo.adapterId;
            tn.header.id = p.targetInfo.id;
            DisplayConfigGetDeviceInfo(ref tn);

            var an = new ADAPTER_NAME();
            an.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_ADAPTER_NAME;
            an.header.size = (uint)Marshal.SizeOf(typeof(ADAPTER_NAME));
            an.header.adapterId = p.targetInfo.adapterId;
            DisplayConfigGetDeviceInfo(ref an);

            uint srcW = 0, srcH = 0;
            if (p.sourceInfo.modeInfoIdx < mc && modes[p.sourceInfo.modeInfoIdx].infoType == DISPLAYCONFIG_MODE_INFO_TYPE_SOURCE)
            {
                byte[] b = modes[p.sourceInfo.modeInfoIdx].raw;
                srcW = BitConverter.ToUInt32(b, 0);
                srcH = BitConverter.ToUInt32(b, 4);
            }

            // DISPLAYCONFIG_VIDEO_SIGNAL_INFO: pixelRate(8) + hSyncFreq(8) + vSyncFreq(8) => activeSize at offset 24 & 28
            uint sigW = 0, sigH = 0;
            if (p.targetInfo.modeInfoIdx < mc && modes[p.targetInfo.modeInfoIdx].infoType == DISPLAYCONFIG_MODE_INFO_TYPE_TARGET)
            {
                byte[] b = modes[p.targetInfo.modeInfoIdx].raw;
                sigW = BitConverter.ToUInt32(b, 24);
                sigH = BitConverter.ToUInt32(b, 28);
            }

            bool hdrSupported = false, hdrEnabled = false;
            string colorEncoding = null;
            uint bpc = 0;
            uint[] supportedNativeHz = new uint[0];
            string devModeRes = null;

            if (onlyActive)
            {
                var ac = new ADVANCED_COLOR_INFO();
                ac.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO;
                ac.header.size = (uint)Marshal.SizeOf(typeof(ADVANCED_COLOR_INFO));
                ac.header.adapterId = p.targetInfo.adapterId;
                ac.header.id = p.targetInfo.id;
                if (DisplayConfigGetDeviceInfo(ref ac) == 0)
                {
                    hdrSupported = (ac.value & 1) != 0;
                    hdrEnabled = (ac.value & 2) != 0;
                    colorEncoding = ColorEncodingName(ac.colorEncoding);
                    bpc = ac.bitsPerColorChannel;
                }

                if (!string.IsNullOrEmpty(sn.gdiName))
                {
                    var curDm = new DEVMODEW();
                    curDm.dmSize = (ushort)Marshal.SizeOf(typeof(DEVMODEW));
                    if (EnumDisplaySettingsExW(sn.gdiName, -1, ref curDm, 0))
                    {
                        devModeRes = curDm.dmPelsWidth + "x" + curDm.dmPelsHeight + "@" + curDm.dmDisplayFrequency + "Hz";
                    }
                    uint targetW = srcW > 0 ? srcW : curDm.dmPelsWidth;
                    uint targetH = srcH > 0 ? srcH : curDm.dmPelsHeight;
                    var hzSet = new HashSet<uint>();
                    var dm = new DEVMODEW();
                    dm.dmSize = (ushort)Marshal.SizeOf(typeof(DEVMODEW));
                    for (int m = 0; EnumDisplaySettingsExW(sn.gdiName, m, ref dm, 0); m++)
                    {
                        if (dm.dmPelsWidth == targetW && dm.dmPelsHeight == targetH) hzSet.Add(dm.dmDisplayFrequency);
                    }
                    var hzList = new List<uint>(hzSet);
                    hzList.Sort();
                    supportedNativeHz = hzList.ToArray();
                }
            }

            double hz = p.targetInfo.refreshRate.Denominator > 0
                ? Math.Round((double)p.targetInfo.refreshRate.Numerator / p.targetInfo.refreshRate.Denominator, 2)
                : 0;

            list.Add(new {
                active = isActive,
                targetAvailable = p.targetInfo.targetAvailable,
                adapterLuid = p.targetInfo.adapterId.HighPart.ToString("X") + ":" + p.targetInfo.adapterId.LowPart.ToString("X"),
                targetId = p.targetInfo.id,
                gdiName = sn.gdiName,
                friendlyName = tn.friendlyName,
                tech = TechName(p.targetInfo.outputTechnology),
                edid = tn.edidMfg.ToString("X4") + ":" + tn.edidProd.ToString("X4"),
                monitorPath = tn.monitorPath,
                adapterPath = an.adapterPath,
                desktopRes = srcW > 0 ? (srcW + "x" + srcH) : null,
                activeSignalRes = sigW > 0 ? (sigW + "x" + sigH) : null,
                currentHz = hz,
                devModeRes = devModeRes,
                supportedNativeHz = supportedNativeHz,
                colorEncoding = colorEncoding,
                bpc = bpc,
                hdrSupported = hdrSupported,
                hdrEnabled = hdrEnabled
            });
        }
        return list.ToArray();
    }

    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    class MMDeviceEnumeratorCom {}

    [Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceEnumerator
    {
        int EnumAudioEndpoints(int dataFlow, uint dwStateMask, out IntPtr ppDevices);
        int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ppEndpoint);
    }

    [Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDevice
    {
        int Activate(ref Guid iid, uint dwClsCtx, IntPtr pActivationParams, out IntPtr ppInterface);
        int OpenPropertyStore(uint stgmAccess, out IntPtr ppProperties);
        int GetId([MarshalAs(UnmanagedType.LPWStr)] out string ppstrId);
        int GetState(out uint pdwState);
    }

    [DllImport("powrprof.dll")]
    public static extern uint PowerGetActiveScheme(IntPtr UserRootPowerKey, out IntPtr ActivePolicyGuid);

    [DllImport("powrprof.dll")]
    public static extern uint PowerReadFriendlyName(IntPtr RootPowerKey, ref Guid SchemeGuid, IntPtr SubGroupOfPowerSettingsGuid, IntPtr PowerSettingGuid, byte[] Buffer, ref uint BufferSize);

    [DllImport("powrprof.dll")]
    public static extern uint PowerReadACValueIndex(IntPtr RootPowerKey, ref Guid SchemeGuid, ref Guid SubGroupOfPowerSettingsGuid, ref Guid PowerSettingGuid, out uint AcValueIndex);

    [DllImport("kernel32.dll")]
    public static extern IntPtr LocalFree(IntPtr hMem);

    static int? ReadAcIndex(ref Guid scheme, Guid subGroup, Guid setting)
    {
        uint val = 0;
        if (PowerReadACValueIndex(IntPtr.Zero, ref scheme, ref subGroup, ref setting, out val) == 0)
        {
            return unchecked((int)val);
        }
        return null;
    }

    public static object GetPowerPolicy()
    {
        IntPtr ptr = IntPtr.Zero;
        if (PowerGetActiveScheme(IntPtr.Zero, out ptr) != 0 || ptr == IntPtr.Zero)
        {
            return new { activeScheme = (string)null, videoIdleAcSeconds = (int?)null, standbyIdleAcSeconds = (int?)null, pcieAspmAcIndex = (int?)null };
        }
        try
        {
            Guid scheme = Marshal.PtrToStructure<Guid>(ptr);
            string friendly = null;
            uint bufSize = 0;
            PowerReadFriendlyName(IntPtr.Zero, ref scheme, IntPtr.Zero, IntPtr.Zero, null, ref bufSize);
            if (bufSize > 0 && bufSize < 4096)
            {
                byte[] buf = new byte[bufSize];
                if (PowerReadFriendlyName(IntPtr.Zero, ref scheme, IntPtr.Zero, IntPtr.Zero, buf, ref bufSize) == 0)
                {
                    friendly = System.Text.Encoding.Unicode.GetString(buf, 0, (int)bufSize).TrimEnd('\0');
                }
            }
            string schemeLabel = string.IsNullOrEmpty(friendly) ? scheme.ToString() : (scheme.ToString() + " (" + friendly + ")");
            var subVideo = new Guid("7516b95f-f776-4464-8c53-06167f40cc99");
            var videoIdle = new Guid("3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e");
            var subSleep = new Guid("238c9fa8-0aad-41ed-83f4-97be242c8f20");
            var standbyIdle = new Guid("29f6c1db-86da-48c5-9fdb-f2b67b1f44da");
            var subPcie = new Guid("501a4d13-42af-4429-9fd1-a8218c268e20");
            var pcieAspm = new Guid("ee12f906-d277-404b-b6da-e5fa1a576df5");
            return new {
                activeScheme = schemeLabel,
                videoIdleAcSeconds = ReadAcIndex(ref scheme, subVideo, videoIdle),
                standbyIdleAcSeconds = ReadAcIndex(ref scheme, subSleep, standbyIdle),
                pcieAspmAcIndex = ReadAcIndex(ref scheme, subPcie, pcieAspm)
            };
        }
        finally
        {
            LocalFree(ptr);
        }
    }

    public static string GetDefaultRenderEndpointId()
    {
        try
        {
            var enumerator = (IMMDeviceEnumerator)(new MMDeviceEnumeratorCom());
            IMMDevice dev;
            if (enumerator.GetDefaultAudioEndpoint(0, 0, out dev) != 0 || dev == null) return null;
            string id;
            dev.GetId(out id);
            return id;
        }
        catch { return null; }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct DEVPROPKEY { public Guid fmtid; public uint pid; }

    private const uint CR_SUCCESS = 0;
    private const uint CR_BUFFER_SMALL = 0x0000001A;
    private const uint CM_LOCATE_DEVNODE_PHANTOM = 0x00000001;
    private const uint DEVPROP_TYPE_FILETIME = 0x00000010;
    private const uint DEVPROP_TYPE_STRING = 0x00000012;

    [DllImport("cfgmgr32.dll", CharSet = CharSet.Unicode)]
    private static extern uint CM_Locate_DevNodeW(out uint pdnDevInst, string pDeviceID, uint ulFlags);

    [DllImport("cfgmgr32.dll", CharSet = CharSet.Unicode)]
    private static extern uint CM_Get_DevNode_PropertyW(
        uint dnDevInst, ref DEVPROPKEY PropertyKey, out uint PropertyType,
        byte[] PropertyBuffer, ref uint PropertyBufferSize, uint ulFlags);

    private static byte[] ReadDevPropRaw(uint devInst, Guid fmtid, uint pid, out uint propType)
    {
        propType = 0;
        var key = new DEVPROPKEY { fmtid = fmtid, pid = pid };
        uint size = 0;
        uint cr = CM_Get_DevNode_PropertyW(devInst, ref key, out propType, null, ref size, 0);
        if (cr != CR_BUFFER_SMALL || size == 0) return null;
        byte[] buf = new byte[size];
        cr = CM_Get_DevNode_PropertyW(devInst, ref key, out propType, buf, ref size, 0);
        return cr == CR_SUCCESS ? buf : null;
    }

    private static string ReadDevPropString(uint devInst, Guid fmtid, uint pid)
    {
        uint propType;
        byte[] buf = ReadDevPropRaw(devInst, fmtid, pid, out propType);
        if (buf == null || propType != DEVPROP_TYPE_STRING) return null;
        return System.Text.Encoding.Unicode.GetString(buf).TrimEnd('\0');
    }

    private static DateTime? ReadDevPropFileTimeUtc(uint devInst, Guid fmtid, uint pid)
    {
        uint propType;
        byte[] buf = ReadDevPropRaw(devInst, fmtid, pid, out propType);
        if (buf == null || propType != DEVPROP_TYPE_FILETIME || buf.Length < 8) return null;
        long ft = BitConverter.ToInt64(buf, 0);
        if (ft <= 0 || ft > 2650467743999999999L) return null;
        return DateTime.FromFileTimeUtc(ft);
    }

    public static object GetMonitorDeviceProperties(string instanceId)
    {
        string parent = null;
        DateTime? lastArrival = null;
        DateTime? lastRemoval = null;
        uint devInst;
        if (!string.IsNullOrEmpty(instanceId) && CM_Locate_DevNodeW(out devInst, instanceId, CM_LOCATE_DEVNODE_PHANTOM) == CR_SUCCESS)
        {
            var gParent = new Guid("4340a6c5-93fa-4706-972c-7b648008a5a7");
            var gTime = new Guid("83da6326-97a6-4088-9453-a1923f573b29");
            parent = ReadDevPropString(devInst, gParent, 8);
            lastArrival = ReadDevPropFileTimeUtc(devInst, gTime, 102);
            lastRemoval = ReadDevPropFileTimeUtc(devInst, gTime, 103);
        }
        return new { parent = parent, lastArrival = lastArrival, lastRemoval = lastRemoval };
    }
}
'@
    Add-Type -TypeDefinition $csharp
}

$activePaths = @([DisplayTopologyNative]::QueryPaths($true))
$allAvailRaw = @([DisplayTopologyNative]::QueryPaths($false))
$availableTargets = @($allAvailRaw | Group-Object { "$($_.adapterLuid)|$($_.targetId)" } | ForEach-Object {
    $first = $_.Group | Sort-Object -Property @{Expression = 'active'; Descending = $true} | Select-Object -First 1
    [pscustomobject]@{
        adapterLuid = $first.adapterLuid
        targetId = $first.targetId
        active = $first.active
        targetAvailable = $first.targetAvailable
        tech = $first.tech
        friendlyName = $first.friendlyName
        edid = $first.edid
        gdiName = $first.gdiName
        monitorPath = $first.monitorPath
        adapterPath = $first.adapterPath
    }
})

$pnpDisplayAndMonitor = @(Get-PnpDevice -Class @('Display', 'Monitor') -ErrorAction Ignore)
$displayAdapters = @($pnpDisplayAndMonitor | Where-Object { $_.Class -eq 'Display' } | Select-Object FriendlyName, Status, Problem, Present, InstanceId)
$monitors = @($pnpDisplayAndMonitor | Where-Object { $_.Class -eq 'Monitor' } | ForEach-Object {
    $instId = $_.InstanceId
    $devProps = [DisplayTopologyNative]::GetMonitorDeviceProperties($instId)
    $lastArr = $devProps.lastArrival
    $lastRem = $devProps.lastRemoval
    [pscustomobject]@{
        friendlyName = $_.FriendlyName
        status = $_.Status
        problem = $_.Problem
        present = $_.Present
        instanceId = $instId
        parent = $devProps.parent
        lastArrival = if ($lastArr -is [datetime]) { $lastArr.ToLocalTime().ToString('yyyy-MM-dd HH:mm:ss') } else { $null }
        lastRemoval = if ($lastRem -is [datetime]) { $lastRem.ToLocalTime().ToString('yyyy-MM-dd HH:mm:ss') } else { $null }
    }
})

$since = (Get-Date).AddHours(-$Hours)
$pnpBlock = [pscustomobject]@{ status = 'skipped'; count = 0; items = @() }
$dispBlock = [pscustomobject]@{ status = 'skipped'; count = 0; items = @() }
$kpBlock = [pscustomobject]@{ status = 'skipped'; count = 0; items = @() }

if (-not $SkipEvents) {
    try {
        $rawPnp = @(Get-WinEvent -FilterHashtable @{ LogName = 'Microsoft-Windows-Kernel-PnP/Device Management'; Id = @(1010); StartTime = $since } -MaxEvents 120 -ErrorAction Stop)
        $pnpItems = @($rawPnp | Where-Object { ([string]$_.Message) -match 'DISPLAY\\|PCI\\VEN_' } | Select-Object -First $MaxEvents | ForEach-Object {
            $m = ([string]$_.Message) -replace '\r?\n', ' '
            if ($m.Length -gt 220) { $m = $m.Substring(0, 220) + '...' }
            [pscustomobject]@{ time = $_.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss.fff'); id = $_.Id; message = $m }
        })
        $pnpBlock = [pscustomobject]@{ status = if ($pnpItems.Count -gt 0) { 'ok' } else { 'empty' }; count = $pnpItems.Count; items = $pnpItems }
    } catch {
        $fq = $_.FullyQualifiedErrorId
        $st = if ($fq -like '*NoMatchingEventsFound*') { 'empty' } elseif ($fq -like '*UnauthorizedAccess*') { 'access-denied' } else { 'error' }
        $pnpBlock = [pscustomobject]@{ status = $st; count = 0; items = @() }
    }

    try {
        $rawDisp = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Display'; Id = @(4107, 4101); StartTime = $since } -MaxEvents $MaxEvents -ErrorAction Stop)
        $dispItems = @($rawDisp | ForEach-Object {
            $m = ([string]$_.Message) -replace '\r?\n', ' '
            if ($m.Length -gt 200) { $m = $m.Substring(0, 200) + '...' }
            [pscustomobject]@{ time = $_.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss.fff'); id = $_.Id; pid = $_.ProcessId; message = $m }
        })
        $dispBlock = [pscustomobject]@{ status = if ($dispItems.Count -gt 0) { 'ok' } else { 'empty' }; count = $dispItems.Count; items = $dispItems }
    } catch {
        $fq = $_.FullyQualifiedErrorId
        $st = if ($fq -like '*NoMatchingEventsFound*') { 'empty' } elseif ($fq -like '*UnauthorizedAccess*') { 'access-denied' } else { 'error' }
        $dispBlock = [pscustomobject]@{ status = $st; count = 0; items = @() }
    }

    try {
        $rawKp = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Kernel-Power'; Id = @(42, 107, 506, 507, 566); StartTime = $since } -MaxEvents $MaxEvents -ErrorAction Stop)
        $kpItems = @($rawKp | ForEach-Object {
            $xml = [xml]$_.ToXml()
            $dm = @{}
            foreach ($d in @($xml.Event.EventData.Data)) {
                if ($null -ne $d -and $d.Name) { $dm[$d.Name] = $d.'#text' }
            }
            [pscustomobject]@{
                time = $_.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss.fff')
                id = $_.Id
                reason = $dm['Reason']
                monitorReason = $dm['MonitorReason']
                prevSession = $dm['PreviousSessionId']
                prevType = $dm['PreviousSessionType']
                nextSession = $dm['NextSessionId']
                nextType = $dm['NextSessionType']
                prevDurationSec = if ($dm['PreviousSessionDurationInUs']) { [math]::Round([double]$dm['PreviousSessionDurationInUs'] / 1000000.0, 1) } else { $null }
            }
        })
        $kpBlock = [pscustomobject]@{ status = if ($kpItems.Count -gt 0) { 'ok' } else { 'empty' }; count = $kpItems.Count; items = $kpItems }
    } catch {
        $fq = $_.FullyQualifiedErrorId
        $st = if ($fq -like '*NoMatchingEventsFound*') { 'empty' } elseif ($fq -like '*UnauthorizedAccess*') { 'access-denied' } else { 'error' }
        $kpBlock = [pscustomobject]@{ status = $st; count = 0; items = @() }
    }
}

$powerPolicy = [DisplayTopologyNative]::GetPowerPolicy()

# Audio default render endpoint using PKEY_Device_FriendlyName ({a45c254e-df1c-4efd-8020-67d146a850e0},2)
$defAudioId = [DisplayTopologyNative]::GetDefaultRenderEndpointId()
$defGuid = $null
if ($defAudioId -and $defAudioId -match '(\{[0-9a-fA-F-]+\})$') { $defGuid = $Matches[1] }
$renderRoot = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render'
$activeRender = @()
$defName = $null
$defIface = $null
if (Test-Path -LiteralPath $renderRoot) {
    foreach ($sub in @(Get-ChildItem -LiteralPath $renderRoot -ErrorAction Ignore)) {
        $devState = (Get-ItemProperty -LiteralPath $sub.PSPath -Name 'DeviceState' -ErrorAction Ignore).PSObject.Properties['DeviceState']?.Value
        if ($devState -eq 1) {
            $propPath = Join-Path $sub.PSPath 'Properties'
            $shortName = (Get-ItemProperty -LiteralPath $propPath -Name '{a45c254e-df1c-4efd-8020-67d146a850e0},2' -ErrorAction Ignore).PSObject.Properties['{a45c254e-df1c-4efd-8020-67d146a850e0},2']?.Value
            $ifaceName = (Get-ItemProperty -LiteralPath $propPath -Name '{b3f8fa53-0004-438e-9003-51a46e139bfc},6' -ErrorAction Ignore).PSObject.Properties['{b3f8fa53-0004-438e-9003-51a46e139bfc},6']?.Value
            $isDef = ($null -ne $defGuid -and $sub.PSChildName -ieq $defGuid)
            if ($isDef) {
                $defName = $shortName
                $defIface = $ifaceName
            }
            $activeRender += [pscustomobject]@{
                guid = $sub.PSChildName
                name = $shortName
                iface = $ifaceName
                isDefault = $isDef
            }
        }
    }
}
$audioState = [pscustomobject]@{
    defaultEndpointId = $defAudioId
    defaultName = $defName
    defaultInterface = $defIface
    activeRenderEndpoints = $activeRender
}

$vddProcs = @(Get-Process -ErrorAction Ignore | Where-Object {
    $_.ProcessName -match '^(GameViewer|Parsec|Sunshine|Apollo|Spacedesk|Deskreen|VirtualDisplay)'
} | Select-Object ProcessName, Id, SessionId)
$vddServices = @(Get-Service -ErrorAction Ignore | Where-Object {
    $_.Name -match 'GameViewer|Parsec|Sunshine|Apollo|Spacedesk|VDD|NVDisplay|DisplayEnhancement'
} | Select-Object Name, Status, StartType)

$summary = ConvertTo-DisplaySummary -ActivePaths $activePaths -PnpRemovals $pnpBlock.items -AudioState $audioState

$payload = [pscustomobject]@{
    schemaVersion = 1
    status = 'complete'
    mode = 'live'
    capturedAt = (Get-Date).ToString('o')
    hoursWindow = $Hours
    activePaths = $activePaths
    availableTargets = $availableTargets
    displayAdapters = $displayAdapters
    monitors = $monitors
    recentEvents = [pscustomobject]@{
        pnpSurpriseRemovals = $pnpBlock
        displayConfigCalls = $dispBlock
        kernelPowerTransitions = $kpBlock
    }
    powerPolicy = $powerPolicy
    audio = $audioState
    virtualDisplaySummary = [pscustomobject]@{
        processes = $vddProcs
        services = $vddServices
    }
    diagnostics = $summary
}

$payload | ConvertTo-Json -Depth 8 -Compress
$global:LASTEXITCODE = 0
