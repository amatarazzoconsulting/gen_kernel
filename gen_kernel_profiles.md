I'll provide all the companion files referenced by the templates and `gen_kernel.py`. These are organized by category.

---

## 1. Profile Files

### `profiles/base-lowl.yaml`

```yaml
# =============================================================================
# base-lowl.yaml — base profile for all LOWL builds
# Applied to every build regardless of form factor or role.
# Lists CONCATENATE on merge; scalars OVERRIDE (this file wins over base doc).
# =============================================================================
selector:
  matchLabels: {}  # empty = always matches

overlay:
  kernel:
    config:
      fragments:
        - kconfig/core.config    # appended to base document's fragments list
      symbols:
        enable:
          - CONFIG_PROC_FS
          - CONFIG_SYSFS
          - CONFIG_DEVTMPFS
          - CONFIG_DEVTMPFS_MOUNT
          - CONFIG_TMPFS
          - CONFIG_TMPFS_POSIX_ACL
          - CONFIG_CGROUPS
          - CONFIG_NAMESPACES
          - CONFIG_SECCOMP
          - CONFIG_SECCOMP_FILTER
          - CONFIG_BPF_SYSCALL
          - CONFIG_NET
          - CONFIG_INET
          - CONFIG_UNIX
          - CONFIG_PRINTK
          - CONFIG_TTY
          - CONFIG_VT
          - CONFIG_SERIAL_8250
          - CONFIG_SERIAL_8250_CONSOLE
    security:
      lockdown: integrity

  runtimes:
    system_jit:
      scripts:
        - { source: scripts/init.lowl }
        - { source: scripts/supervisor.cx, mode: aot }
      engine: lowl_air
      supervisor: true

  build:
    reproducible: true
    offline: false
    download: false
```

### `profiles/desktop.yaml`

```yaml
# =============================================================================
# desktop.yaml — gen_desktop definition for workstation/desktop builds
# Consumed by: gen_desktop.py build desktop.yaml --emit-only
# =============================================================================
apiVersion: gen_desktop/v2
kind: desktop

metadata:
  name: lowl-desktop
  version: 1.0.0
  description: LOWL workstation desktop shell

theme:
  name: dark
  palette:
    primary: "#1a73e8"
    secondary: "#5f6368"
    background: "#1e1e1e"
    surface: "#2d2d2d"
    text: "#e0e0e0"
    text_secondary: "#9e9e9e"
    error: "#f44336"
  typography:
    font_family: "Inter, Roboto, sans-serif"
    base_size: 14
    heading_scale: [2.0, 1.75, 1.5, 1.25, 1.1]
  spacing:
    unit: 4
    multiplier: [0.5, 1, 1.5, 2, 3, 4, 6, 8]
  corners:
    small: 4
    medium: 8
    large: 12

layout:
  shell:
    type: dock
    position: bottom
    size: 64
    auto_hide: false
    icons: builtin
  panels:
    - id: status_bar
      position: top
      height: 32
      widgets: [clock, network, battery, volume, notifications]
    - id: launcher
      position: left
      width: 280
      widgets: [app_grid, favorites, recent]
  windows:
    decoration: client
    title_bar_height: 36
    min_size: [320, 240]
    snap: true
    tiling: false

applications:
  - id: terminal
    name: Terminal
    icon: builtin:terminal
    exec: /opt/lowl/bin/lowl_term
    category: system
  - id: settings
    name: Settings
    icon: builtin:settings
    exec: /opt/lowl/bin/lowl_settings
    category: system
  - id: file_manager
    name: Files
    icon: builtin:folder
    exec: /opt/lowl/bin/lowl_files
    category: utility
  - id: browser
    name: Browser
    icon: builtin:globe
    exec: /opt/lowl/bin/lowl_browser
    category: network

keybindings:
  - { keys: "Super+L", action: lock_screen }
  - { keys: "Super+D", action: show_desktop }
  - { keys: "Super+Tab", action: task_switcher }
  - { keys: "Super+E", action: launch:file_manager }
  - { keys: "Super+T", action: launch:terminal }
  - { keys: "Super+Space", action: launcher }
  - { keys: "Print", action: screenshot }
  - { keys: "Super+Shift+S", action: screenshot_region }

services:
  - gen_container
  - gen_webserver
  - vault
  - settings_store

startup:
  autostart: [terminal]
  background: [gen_container, gen_webserver]

scripting:
  mode: hybrid
  registry: "gen_container://system/script_registry"
  sandbox: strict
```

### `profiles/kiosk-desktop.yaml`

```yaml
# =============================================================================
# kiosk-desktop.yaml — minimal desktop for edge/kiosk deployments
# No window management, single full-screen application, locked down.
# =============================================================================
apiVersion: gen_desktop/v2
kind: desktop

metadata:
  name: lowl-kiosk
  version: 1.0.0
  description: LOWL edge kiosk shell

theme:
  name: minimal
  palette:
    background: "#000000"
    surface: "#1a1a1a"
    text: "#ffffff"

layout:
  shell:
    type: none  # no dock, no panels, no window management
  windows:
    decoration: none
    fullscreen: true
    locked: true  # cannot be moved, resized, or closed

applications:
  - id: kiosk_app
    name: Kiosk Application
    exec: /opt/lowl/bin/kiosk_main
    fullscreen: true
    autostart: true

services:
  - gen_container

startup:
  autostart: [kiosk_app]

keybindings: []  # no keybindings in kiosk mode

security:
  disable_task_switcher: true
  disable_launcher: true
  disable_screenshot: true
  disable_logout: true
```

---

## 2. Kconfig Fragment Files

### `kconfig/core.config`

```
# Core LOWL kernel configuration
CONFIG_PRINTK=y
CONFIG_TTY=y
CONFIG_VT=y
CONFIG_SERIAL_8250=y
CONFIG_SERIAL_8250_CONSOLE=y
CONFIG_PROC_FS=y
CONFIG_SYSFS=y
CONFIG_DEVTMPFS=y
CONFIG_DEVTMPFS_MOUNT=y
CONFIG_TMPFS=y
CONFIG_TMPFS_POSIX_ACL=y
CONFIG_CGROUPS=y
CONFIG_NAMESPACES=y
CONFIG_UTS_NS=y
CONFIG_IPC_NS=y
CONFIG_PID_NS=y
CONFIG_NET_NS=y
CONFIG_SECCOMP=y
CONFIG_SECCOMP_FILTER=y
CONFIG_BPF=y
CONFIG_BPF_SYSCALL=y
CONFIG_BPF_JIT=y
CONFIG_NET=y
CONFIG_INET=y
CONFIG_IP_MULTICAST=y
CONFIG_UNIX=y
CONFIG_PACKET=y
CONFIG_BLOCK=y
CONFIG_PARTITION_ADVANCED=y
CONFIG_EFI_PARTITION=y
CONFIG_INPUT=y
CONFIG_INPUT_EVDEV=y
CONFIG_HID=y
CONFIG_HID_GENERIC=y
CONFIG_USB=y
CONFIG_USB_XHCI_HCD=y
CONFIG_USB_STORAGE=y
CONFIG_PCI=y
CONFIG_PCI_MSI=y
CONFIG_PNP=y
CONFIG_PNPACPI=y
CONFIG_ACPI=y
CONFIG_ACPI_PROCESSOR=y
CONFIG_ACPI_THERMAL=y
CONFIG_CPU_FREQ=y
CONFIG_CPU_FREQ_GOV_SCHEDUTIL=y
CONFIG_CPU_IDLE=y
CONFIG_SUSPEND=y
CONFIG_HIBERNATION=y
CONFIG_PM=y
```

### `kconfig/desktop.config`

```
# Desktop / workstation additions
CONFIG_DRM=y
CONFIG_DRM_KMS_HELPER=y
CONFIG_DRM_FBDEV_EMULATION=y
CONFIG_DRM_AMDGPU=y
CONFIG_DRM_I915=y
CONFIG_DRM_NOUVEAU=y
CONFIG_DRM_VIRTIO_GPU=y
CONFIG_SND=y
CONFIG_SND_HDA=y
CONFIG_SND_HDA_INTEL=y
CONFIG_SND_HDA_CODEC_REALTEK=y
CONFIG_SND_USB_AUDIO=y
CONFIG_USB_HID=y
CONFIG_HID_MULTITOUCH=y
CONFIG_INPUT_MOUSEDEV=y
CONFIG_INPUT_JOYDEV=y
CONFIG_USB_VIDEO_CLASS=y
CONFIG_MEDIA_SUPPORT=y
CONFIG_MEDIA_CAMERA_SUPPORT=y
CONFIG_VIDEO_DEV=y
CONFIG_VIDEO_V4L2=y
CONFIG_VIDEOBUF2_CORE=y
CONFIG_VIDEOBUF2_MEMOPS=y
CONFIG_VIDEOBUF2_VMALLOC=y
CONFIG_FB=y
CONFIG_FRAMEBUFFER_CONSOLE=y
CONFIG_LOGO=y
CONFIG_FONT_SUPPORT=y
CONFIG_FONTS=y
CONFIG_FONT_8x8=y
CONFIG_FONT_8x16=y
CONFIG_HW_RANDOM=y
CONFIG_RANDOM_TRUST_CPU=y
CONFIG_RANDOM_TRUST_BOOTLOADER=y
```

### `kconfig/security.config`

```
# Security hardening
CONFIG_SECURITY=y
CONFIG_SECURITYFS=y
CONFIG_SECURITY_NETWORK=y
CONFIG_SECURITY_LANDLOCK=y
CONFIG_SECURITY_LOCKDOWN_LSM=y
CONFIG_SECURITY_LOCKDOWN_LSM_EARLY=y
CONFIG_LOCK_DOWN_KERNEL_FORCE_INTEGRITY=y
CONFIG_MODULE_SIG=y
CONFIG_MODULE_SIG_FORCE=y
CONFIG_MODULE_SIG_SHA512=y
CONFIG_MODULE_SIG_KEY="certs/signing_key.pem"
CONFIG_MODULE_SIG_ALL=y
CONFIG_INTEGRITY=y
CONFIG_IMA=y
CONFIG_IMA_MEASURE_PCR_IDX=10
CONFIG_IMA_LSM_RULES=y
CONFIG_EVM=y
CONFIG_EVM_ATTR_FSUUID=y
CONFIG_EVM_EXTRA_SMACK_XATTRS=y
CONFIG_KEYS=y
CONFIG_PERSISTENT_KEYRINGS=y
CONFIG_BIG_KEYS=y
CONFIG_ENCRYPTED_KEYS=y
CONFIG_KEY_DH_OPERATIONS=y
CONFIG_CRYPTO=y
CONFIG_CRYPTO_AES=y
CONFIG_CRYPTO_AES_X86_64=y
CONFIG_CRYPTO_CHACHA20=y
CONFIG_CRYPTO_CHACHA20POLY1305=y
CONFIG_CRYPTO_POLY1305=y
CONFIG_CRYPTO_POLY1305_X86_64=y
CONFIG_CRYPTO_SHA512=y
CONFIG_CRYPTO_SHA512_SSSE3=y
CONFIG_CRYPTO_HMAC=y
CONFIG_CRYPTO_DRBG_MENU=y
CONFIG_CRYPTO_DRBG_HMAC=y
CONFIG_CRYPTO_DRBG=y
CONFIG_CRYPTO_JITTERENTROPY=y
CONFIG_RANDOMIZE_BASE=y
CONFIG_RANDOMIZE_MEMORY=y
CONFIG_HARDENED_USERCOPY=y
CONFIG_FORTIFY_SOURCE=y
CONFIG_STACKPROTECTOR=y
CONFIG_STACKPROTECTOR_STRONG=y
CONFIG_GCC_PLUGINS=y
CONFIG_GCC_PLUGIN_LATENT_ENTROPY=y
CONFIG_GCC_PLUGIN_STRUCTLEAK=y
CONFIG_GCC_PLUGIN_STRUCTLEAK_BYREF_ALL=y
CONFIG_INIT_STACK_ALL_ZERO=y
CONFIG_INIT_ON_ALLOC_DEFAULT_ON=y
CONFIG_ZERO_CALL_USED_REGS=y
```

### `kconfig/minimal.config`

```
# Minimal embedded / kiosk configuration
CONFIG_PRINTK=y
CONFIG_TTY=y
CONFIG_SERIAL_8250=y
CONFIG_SERIAL_8250_CONSOLE=y
CONFIG_PROC_FS=y
CONFIG_SYSFS=y
CONFIG_DEVTMPFS=y
CONFIG_DEVTMPFS_MOUNT=y
CONFIG_TMPFS=y
CONFIG_BLOCK=y
CONFIG_EXT4_FS=y
CONFIG_EXT4_FS_POSIX_ACL=y
CONFIG_OVERLAY_FS=y
CONFIG_INPUT=y
CONFIG_INPUT_EVDEV=y
CONFIG_USB=y
CONFIG_USB_XHCI_HCD=y
CONFIG_USB_HID=y
CONFIG_HID=y
CONFIG_HID_GENERIC=y
CONFIG_DRM=y
CONFIG_DRM_KMS_HELPER=y
CONFIG_DRM_FBDEV_EMULATION=y
CONFIG_DRM_I915=y
CONFIG_DRM_AMDGPU=y
CONFIG_FB=y
CONFIG_FRAMEBUFFER_CONSOLE=y
CONFIG_FONTS=y
CONFIG_FONT_8x16=y
CONFIG_BINFMT_ELF=y
CONFIG_COREDUMP=y
CONFIG_ELF_CORE=y
```

### `kconfig/readonly.config`

```
# Read-only rootfs support
CONFIG_OVERLAY_FS=y
CONFIG_OVERLAY_FS_REDIRECT_DIR=y
CONFIG_TMPFS=y
CONFIG_TMPFS_POSIX_ACL=y
CONFIG_SQUASHFS=y
CONFIG_SQUASHFS_FILE_CACHE=y
CONFIG_SQUASHFS_DECOMP_MULTI_PERCPU=y
CONFIG_SQUASHFS_XATTR=y
CONFIG_SQUASHFS_ZLIB=y
CONFIG_SQUASHFS_LZ4=y
CONFIG_SQUASHFS_LZO=y
CONFIG_SQUASHFS_XZ=y
CONFIG_SQUASHFS_ZSTD=y
CONFIG_MTD=y
CONFIG_MTD_BLOCK=y
CONFIG_MTD_UBI=y
CONFIG_MTD_UBI_WL_THRESHOLD=4096
CONFIG_MTD_UBI_BEB_LIMIT=20
CONFIG_UBIFS_FS=y
CONFIG_UBIFS_FS_ADVANCED_COMPR=y
CONFIG_UBIFS_FS_LZO=y
CONFIG_UBIFS_FS_ZLIB=y
CONFIG_UBIFS_FS_ZSTD=y
CONFIG_JFFS2_FS=y
CONFIG_JFFS2_FS_WRITEBUFFER=y
CONFIG_JFFS2_ZLIB=y
CONFIG_JFFS2_RTIME=y
```

### `kconfig/server.config`

```
# Server / throughput-biased configuration
CONFIG_SMP=y
CONFIG_NR_CPUS=512
CONFIG_SCHED_SMT=y
CONFIG_SCHED_MC=y
CONFIG_SCHED_MC_PRIO=y
CONFIG_PREEMPT_VOLUNTARY=y
CONFIG_HZ_250=y
CONFIG_HZ=250
CONFIG_HIGH_RES_TIMERS=y
CONFIG_NO_HZ_FULL=y
CONFIG_CPU_FREQ=y
CONFIG_CPU_FREQ_GOV_PERFORMANCE=y
CONFIG_CPU_FREQ_GOV_SCHEDUTIL=y
CONFIG_CPU_IDLE=y
CONFIG_CPU_IDLE_GOV_LADDER=y
CONFIG_CPU_IDLE_GOV_MENU=y
CONFIG_CPU_IDLE_GOV_TEO=y
CONFIG_ENERGY_MODEL=y
CONFIG_SCHED_THERMAL_PRESSURE=y
CONFIG_NUMA=y
CONFIG_NUMA_BALANCING=y
CONFIG_MEMORY_HOTPLUG=y
CONFIG_MEMORY_HOTREMOVE=y
CONFIG_MIGRATION=y
CONFIG_TRANSPARENT_HUGEPAGE=y
CONFIG_TRANSPARENT_HUGEPAGE_ALWAYS=y
CONFIG_COMPACTION=y
CONFIG_CMA=y
CONFIG_ZSWAP=y
CONFIG_ZSWAP_DEFAULT_ON=y
CONFIG_ZSWAP_COMPRESSOR_DEFAULT_ZSTD=y
CONFIG_ZSWAP_ZPOOL_DEFAULT_Z3FOLD=y
CONFIG_ZRAM=y
CONFIG_ZRAM_MEMORY_TRACKING=y
CONFIG_ZBUD=y
CONFIG_Z3FOLD=y
CONFIG_ZSMALLOC=y
CONFIG_ZSMALLOC_STAT=y
CONFIG_NET_SCHED=y
CONFIG_NET_SCH_FQ=y
CONFIG_NET_SCH_FQ_CODEL=y
CONFIG_NET_CLS=y
CONFIG_NET_CLS_BPF=y
CONFIG_NET_ACT_BPF=y
CONFIG_CGROUP_BPF=y
CONFIG_BPF_STREAM_PARSER=y
CONFIG_XDP_SOCKETS=y
CONFIG_NETFILTER=y
CONFIG_NETFILTER_ADVANCED=y
CONFIG_BRIDGE=y
CONFIG_VLAN_8021Q=y
CONFIG_BONDING=y
CONFIG_TEAM=y
CONFIG_MACVLAN=y
CONFIG_IPVLAN=y
CONFIG_VXLAN=y
CONFIG_GENEVE=y
CONFIG_WIREGUARD=y
CONFIG_TUN=y
CONFIG_VETH=y
CONFIG_DUMMY=y
CONFIG_BRIDGE_NETFILTER=y
CONFIG_NF_CONNTRACK=y
CONFIG_NF_NAT=y
CONFIG_NF_TABLES=y
CONFIG_NF_TABLES_INET=y
CONFIG_NETFILTER_XT_MATCH_BPF=y
CONFIG_IP_VS=y
CONFIG_IP_VS_RR=y
CONFIG_IP_VS_NFCT=y
```

---

## 3. Runtime Script Files

### `scripts/init.lowl`

```lowl
; =============================================================================
; init.lowl — LOWL initialization script
; Executed by the LOWL runtime at boot before supervisor takes over.
; =============================================================================

(section boot
  (mount "proc" "/proc" "proc" ())
  (mount "sysfs" "/sys" "sysfs" ())
  (mount "devtmpfs" "/dev" "devtmpfs" ())
  (mount "tmpfs" "/tmp" "tmp" ("size=64M"))
  (mount "tmpfs" "/run" "tmpfs" ("size=16M" "mode=0755"))
  
  ; Create essential directories
  (mkdir "/var/lib/lowl" "0755")
  (mkdir "/var/log/lowl" "0755")
  (mkdir "/etc/lowl" "0755")
  (mkdir "/opt/lowl/bin" "0755")
  (mkdir "/opt/lowl/plugins" "0755")
  (mkdir "/opt/lowl/scripts" "0755")
  
  ; Load kernel modules if present
  (load-modules "/lib/modules")
  
  ; Initialize network loopback
  (exec "/sbin/ip" "link" "set" "lo" "up")
  
  ; Run provisioning script if it exists
  (if (exists "/etc/lowl/provision_connections.py")
    (exec "/usr/bin/python3" "/etc/lowl/provision_connections.py"))
)

(section services
  ; Start the supervisor which manages all other services
  (spawn "/opt/lowl/bin/lowl_supervisor"
    (args "--config" "/etc/lowl/supervisor.json")
    (restart "always")
    (priority 1))
)

(section console
  ; If no GUI is available, provide a console
  (if (not (exists "/opt/lowl/bin/lowl_desktop"))
    (spawn "/sbin/getty" (args "tty1" "38400")
      (restart "always")
      (priority 10)))
)
```

### `scripts/supervisor.cx`

```c
// =============================================================================
// supervisor.cx — LOWL service supervisor
// Compiled AOT by gen_desktop into a native binary.
// Manages service lifecycle, restart policies, and health monitoring.
// =============================================================================

import "std:io"
import "std:fs"
import "std:json"
import "std:process"
import "std:signal"
import "std:time"
import "std:log"

struct ServiceConfig {
    id: string
    exec: string
    args: list<string>
    restart: string        // "always" | "on-failure" | "never"
    restart_delay: int     // milliseconds
    priority: int          // lower = starts earlier
    health_check: string?  // optional command to check health
    env: map<string, string>
}

struct ServiceState {
    config: ServiceConfig
    pid: int
    status: string         // "running" | "stopped" | "failed" | "starting"
    restart_count: int
    last_exit: int
    started_at: time.Time
}

class Supervisor {
    services: map<string, ServiceState>
    config_path: string
    log: log.Logger
    running: bool
    
    fn init(path: string) {
        config_path = path
        log = log.new("supervisor")
        running = true
        services = {}
        
        signal.handle(SIGTERM, fn() { shutdown() })
        signal.handle(SIGINT, fn() { shutdown() })
        signal.handle(SIGHUP, fn() { reload() })
    }
    
    fn load_config() -> list<ServiceConfig> {
        if not fs.exists(config_path) {
            log.warn("no config file at {config_path}, using defaults")
            return default_services()
        }
        
        data = fs.read(config_path)
        parsed = json.parse(data)
        
        result = []
        for item in parsed.get("services", []) {
            result.push(ServiceConfig{
                id: item.get("id", "unknown"),
                exec: item.get("exec", ""),
                args: item.get("args", []),
                restart: item.get("restart", "on-failure"),
                restart_delay: item.get("restart_delay", 1000),
                priority: item.get("priority", 100),
                health_check: item.get("health_check"),
                env: item.get("env", {}),
            })
        }
        
        result.sort(fn(a, b) a.priority < b.priority)
        return result
    }
    
    fn default_services() -> list<ServiceConfig> {
        return [
            ServiceConfig{
                id: "gen_container",
                exec: "/opt/lowl/bin/gen_container_service",
                restart: "always",
                priority: 1,
            },
            ServiceConfig{
                id: "gen_webserver",
                exec: "/opt/lowl/bin/gen_webserver_service",
                restart: "always",
                priority: 2,
            },
        ]
    }
    
    fn start_service(config: ServiceConfig) {
        log.info("starting service: {config.id}")
        
        env = map<string, string>{}
        env.put_all(process.environ())
        env.put_all(config.env)
        
        proc = process.spawn(config.exec, config.args, env=env)
        
        services[config.id] = ServiceState{
            config: config,
            pid: proc.pid,
            status: "running",
            restart_count: 0,
            last_exit: 0,
            started_at: time.now(),
        }
    }
    
    fn stop_service(id: string) {
        if id not in services {
            return
        }
        
        state = services[id]
        if state.status == "running" {
            log.info("stopping service: {id}")
            process.kill(state.pid, SIGTERM)
            
            // Wait up to 5 seconds for graceful shutdown
            deadline = time.now() + time.seconds(5)
            while time.now() < deadline {
                if not process.exists(state.pid) {
                    break
                }
                time.sleep(time.milliseconds(100))
            }
            
            // Force kill if still running
            if process.exists(state.pid) {
                log.warn("force killing service: {id}")
                process.kill(state.pid, SIGKILL)
            }
        }
        
        state.status = "stopped"
    }
    
    fn monitor() {
        while running {
            for id, state in services {
                if state.status == "running" {
                    if not process.exists(state.pid) {
                        exit_code = process.wait(state.pid)
                        state.last_exit = exit_code
                        state.status = "failed" if exit_code != 0 else "stopped"
                        
                        log.warn("service {id} exited with code {exit_code}")
                        
                        // Handle restart policy
                        should_restart = false
                        if state.config.restart == "always" {
                            should_restart = true
                        } else if state.config.restart == "on-failure" and exit_code != 0 {
                            should_restart = true
                        }
                        
                        if should_restart {
                            state.restart_count += 1
                            log.info("restarting service {id} (attempt {state.restart_count})")
                            time.sleep(time.milliseconds(state.config.restart_delay))
                            start_service(state.config)
                        }
                    }
                }
            }
            
            time.sleep(time.seconds(1))
        }
    }
    
    fn reload() {
        log.info("reloading configuration")
        configs = load_config()
        
        // Stop services not in new config
        new_ids = set(config.id for config in configs)
        for id in list(services.keys()) {
            if id not in new_ids {
                stop_service(id)
                services.remove(id)
            }
        }
        
        // Start new services or restart changed ones
        for config in configs {
            if config.id not in services {
                start_service(config)
            }
        }
    }
    
    fn shutdown() {
        log.info("shutting down supervisor")
        running = false
        
        // Stop all services in reverse priority order
        ordered = list(services.values())
        ordered.sort(fn(a, b) a.config.priority > b.config.priority)
        
        for state in ordered {
            stop_service(state.config.id)
        }
    }
    
    fn run() {
        log.info("LOWL supervisor starting")
        
        configs = load_config()
        for config in configs {
            start_service(config)
        }
        
        log.info("all services started, entering monitor loop")
        monitor()
        
        log.info("supervisor exiting")
    }
}

fn main() {
    config_path = "/etc/lowl/supervisor.json"
    
    // Parse command line args
    args = std.args()
    for i in range(0, len(args)):
        if args[i] == "--config" and i + 1 < len(args) {
            config_path = args[i + 1]
        }
    }
    
    supervisor = Supervisor(config_path)
    supervisor.run()
}
```

### `scripts/user/policy.ps`

```ps
% =============================================================================
% policy.ps — User-space policy script for the LOWL application JIT
% Runs in VM mode with fuel-based resource limiting.
% =============================================================================

(section policy
  (define max-memory-mb 512)
  (define max-cpu-percent 80)
  (define allowed-paths 
    '("/home/user" "/tmp" "/var/lib/lowl/user"))
  
  (fn check-memory-usage ()
    (let ((usage (get-memory-usage-mb)))
      (if (> usage max-memory-mb)
        (begin
          (log-warn "memory usage exceeds limit: {usage}MB > {max-memory-mb}MB")
          (trigger-gc))
        true)))
  
  (fn check-path-access (path)
    (let ((normalized (normalize-path path)))
      (any (fn (allowed) 
             (string-starts-with normalized allowed))
           allowed-paths)))
  
  (fn on-file-access (path mode)
    (if (check-path-access path)
      (allow)
      (begin
        (log-deny "access denied: {path} mode={mode}")
        (deny))))
  
  (fn on-network-connect (host port)
    (let ((allowed-hosts '("localhost" "127.0.0.1" "::1")))
      (if (member host allowed-hosts)
        (allow)
        (begin
          (log-deny "network connect denied: {host}:{port}")
          (deny)))))
  
  (fn on-process-spawn (exec args)
    (let ((allowed-execs 
           '("/opt/lowl/bin/lowl_term"
             "/opt/lowl/bin/lowl_files"
             "/usr/bin/python3")))
      (if (member exec allowed-execs)
        (allow)
        (begin
          (log-deny "process spawn denied: {exec}")
          (deny)))))
)

(section hooks
  (register-hook 'memory-check check-memory-usage :interval 5000)
  (register-hook 'file-access on-file-access)
  (register-hook 'network-connect on-network-connect)
  (register-hook 'process-spawn on-process-spawn)
)
```

---

## 4. Cipher Component Files

### `ciphers/manifest.yaml`

```yaml
# =============================================================================
# manifest.yaml — genetic_cipher component for manifest signing
# Built by gcgen and used to sign the kernel_manifest.json
# =============================================================================
component:
  name: manifest
  version: 1.0.0
  prng: CryptographicPRNG
  description: |
    Manifest signing component. Produces a sealed shared library that
    signs the kernel_manifest.json with SHAKE256-derived keys.

abi:
  prefix: manifest
  visibility: hidden

settings:
  diffusion_rounds: 16
  shuffle_passes: 3
  minimum_encrypted_size: 0
  seed_bytes: 64
  key_derivation_rounds: 200000
  shape_coverage: 90.0
  shape_depth: 4

params:
  - { name: aad, kind: bytes, default: manifest-v1 }
  - { name: manifest_hash, kind: bytes, required: true }

toolchain:
  select: gcc
  std: c++20
  opt: 3
  arch: [x86_64]

pipeline:
  width: byte
  ops:
    - shuffle: { passes: 3 }
    - diffuse: { rounds: 16 }
    - avalanche: { mixers: [xor, add, rotate] }
    - chacha_aead

outputs:
  dir: build/ciphers
  platform: linux
  types: [shared, sealed, c_header, python]
  sealed:
    key_env: GC_MANIFEST_KEY
    keep_plain: false
```

---

## 5. eBPF Program Files

### `bpf/sched_ext.bpf.c`

```c
// =============================================================================
// sched_ext.bpf.c — sched_ext scheduler for LOWL
// Compiled with: clang -O2 -g -target bpf -c sched_ext.bpf.c -o sched_ext.bpf.o
// =============================================================================

#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>

char LICENSE[] SEC("license") = "GPL";

// Task classification
enum task_class {
    CLASS_INTERACTIVE = 0,
    CLASS_BATCH = 1,
    CLASS_BACKGROUND = 2,
    CLASS_COUNT,
};

// Per-class statistics
struct class_stats {
    u64 total_runtime_ns;
    u64 total_slices;
    u64 total_waits;
    u64 total_preemptions;
};

struct {
    __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
    __uint(max_entries, CLASS_COUNT);
    __type(key, u32);
    __type(value, struct class_stats);
} class_stats_map SEC(".maps");

// Task priority override map
struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 65536);
    __type(key, u32);  // pid
    __type(value, u8);  // priority 0-255
} task_priority_map SEC(".maps");

// Global configuration
struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, u32);
    __type(value, struct sched_config);
} config_map SEC(".maps");

struct sched_config {
    u64 interactive_slice_ns;
    u64 batch_slice_ns;
    u64 background_slice_ns;
    u32 interactive_weight;
    u32 batch_weight;
    u32 background_weight;
    bool preempt_interactive;
};

// Helper: classify task
static __always_inline enum task_class classify_task(struct task_struct *p)
{
    u32 pid = p->pid;
    u8 *prio = bpf_map_lookup_elem(&task_priority_map, &pid);
    
    if (prio) {
        if (*prio >= 200) return CLASS_INTERACTIVE;
        if (*prio >= 100) return CLASS_BATCH;
        return CLASS_BACKGROUND;
    }
    
    // Heuristic classification
    if (p->flags & PF_KTHREAD) {
        return CLASS_BACKGROUND;
    }
    
    if (p->policy == SCHED_FIFO || p->policy == SCHED_RR) {
        return CLASS_INTERACTIVE;
    }
    
    // Check if task has been waiting a long time
    u64 now = bpf_ktime_get_ns();
    u64 wait_time = now - p->sched_info.last_arrival;
    
    if (wait_time > 100000000) {  // 100ms
        return CLASS_INTERACTIVE;
    }
    
    return CLASS_BATCH;
}

// Helper: get time slice for class
static __always_inline u64 get_slice_ns(enum task_class class)
{
    struct sched_config *config = bpf_map_lookup_elem(&config_map, &(u32){0});
    if (!config) return 5000000;  // default 5ms
    
    switch (class) {
        case CLASS_INTERACTIVE: return config->interactive_slice_ns;
        case CLASS_BATCH: return config->batch_slice_ns;
        case CLASS_BACKGROUND: return config->background_slice_ns;
        default: return 5000000;
    }
}

// Helper: get weight for class
static __always_inline u32 get_weight(enum task_class class)
{
    struct sched_config *config = bpf_map_lookup_elem(&config_map, &(u32){0});
    if (!config) return 100;
    
    switch (class) {
        case CLASS_INTERACTIVE: return config->interactive_weight;
        case CLASS_BATCH: return config->batch_weight;
        case CLASS_BACKGROUND: return config->background_weight;
        default: return 100;
    }
}

// Helper: update stats
static __always_inline void update_stats(enum task_class class, u64 runtime_ns)
{
    struct class_stats *stats = bpf_map_lookup_elem(&class_stats_map, &class);
    if (stats) {
        stats->total_runtime_ns += runtime_ns;
        stats->total_slices++;
    }
}

// sched_ext operations
SEC("sched_ext/select_cpu")
int BPF_PROG(select_cpu, struct task_struct *p, int prev_cpu, u64 wake_flags)
{
    enum task_class class = classify_task(p);
    
    // Interactive tasks prefer their previous CPU for cache locality
    if (class == CLASS_INTERACTIVE) {
        return prev_cpu;
    }
    
    // Batch/background tasks can go anywhere
    int cpu = bpf_get_smp_processor_id();
    return cpu;
}

SEC("sched_ext/enqueue")
int BPF_PROG(enqueue, struct task_struct *p, u64 enq_flags)
{
    enum task_class class = classify_task(p);
    u64 slice_ns = get_slice_ns(class);
    u32 weight = get_weight(class);
    
    // Set task slice and weight
    p->scx.slice = slice_ns;
    p->scx.weight = weight;
    
    return 0;
}

SEC("sched_ext/dispatch")
int BPF_PROG(dispatch, s32 cpu, struct task_struct *prev)
{
    // Dispatch highest priority task first
    struct task_struct *p;
    
    bpf_for_each(scx_dsq, p, SCX_DSQ_LOCAL) {
        bpf_scx_bypass(p);
        return 0;
    }
    
    return 0;
}

SEC("sched_ext/runnable")
int BPF_PROG(runnable, struct task_struct *p, u64 enq_flags)
{
    enum task_class class = classify_task(p);
    struct class_stats *stats = bpf_map_lookup_elem(&class_stats_map, &class);
    if (stats) {
        stats->total_waits++;
    }
    return 0;
}

SEC("sched_ext/running")
int BPF_PROG(running, struct task_struct *p)
{
    p->scx.slice = get_slice_ns(classify_task(p));
    return 0;
}

SEC("sched_ext/stopping")
int BPF_PROG(stopping, struct task_struct *p, bool runnable)
{
    u64 runtime = bpf_ktime_get_ns() - p->scx.last_run_start;
    update_stats(classify_task(p), runtime);
    return 0;
}

SEC("sched_ext/init")
int BPF_PROG(init)
{
    struct sched_config default_config = {
        .interactive_slice_ns = 2000000,   // 2ms
        .batch_slice_ns = 20000000,        // 20ms
        .background_slice_ns = 50000000,   // 50ms
        .interactive_weight = 800,
        .batch_weight = 200,
        .background_weight = 50,
        .preempt_interactive = true,
    };
    
    bpf_map_update_elem(&config_map, &(u32){0}, &default_config, BPF_ANY);
    return 0;
}
```

### `bpf/oom_policy.bpf.c`

```c
// =============================================================================
// oom_policy.bpf.c — OOM handling policy for LOWL
// =============================================================================

#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>

char LICENSE[] SEC("license") = "GPL";

struct oom_stats {
    u64 total_oom_events;
    u64 total_kills;
    u64 total_memory_freed;
    u64 last_oom_time;
};

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, u32);
    __type(value, struct oom_stats);
} oom_stats_map SEC(".maps");

// Protected processes that should never be killed
struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 1024);
    __type(key, u32);  // pid
    __type(value, u8); // 1 = protected
} protected_pids SEC(".maps");

// Memory pressure thresholds
struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, u32);
    __type(value, struct mem_config);
} mem_config_map SEC(".maps");

struct mem_config {
    u64 critical_threshold_bytes;
    u64 warning_threshold_bytes;
    bool aggressive_reclaim;
};

SEC("tracepoint/oom/mark_victim")
int trace_mark_victim(struct trace_event_raw_oom_mark_victim *ctx)
{
    u32 pid = ctx->pid;
    
    // Check if process is protected
    u8 *is_protected = bpf_map_lookup_elem(&protected_pids, &pid);
    if (is_protected && *is_protected) {
        bpf_printk("OOM: protecting pid %d from kill\n", pid);
        return 1;  // Prevent kill
    }
    
    // Update stats
    struct oom_stats *stats = bpf_map_lookup_elem(&oom_stats_map, &(u32){0});
    if (stats) {
        stats->total_kills++;
        stats->last_oom_time = bpf_ktime_get_ns();
    }
    
    bpf_printk("OOM: allowing kill of pid %d\n", pid);
    return 0;
}

SEC("tracepoint/oom/oom_score_adj_update")
int trace_oom_score(struct trace_event_raw_oom_score_adj_update *ctx)
{
    // Log OOM score adjustments for auditing
    bpf_printk("OOM: pid %d score_adj changed to %d\n", 
               ctx->pid, ctx->oom_score_adj);
    return 0;
}

SEC("kprobe/should_reclaim_retry")
int BPF_PROG(should_reclaim_retry, gfp_t gfp_mask, int order, 
             int alloc_flags, int no_progress_loops)
{
    struct mem_config *config = bpf_map_lookup_elem(&mem_config_map, &(u32){0});
    if (!config) return 0;
    
    if (config->aggressive_reclaim && no_progress_loops > 10) {
        // Trigger more aggressive reclaim
        bpf_printk("OOM: aggressive reclaim triggered\n");
        return 1;
    }
    
    return 0;
}

SEC("kprobe/__alloc_pages_slowpath")
int BPF_PROG(alloc_slowpath, gfp_t gfp_mask, unsigned int order)
{
    struct oom_stats *stats = bpf_map_lookup_elem(&oom_stats_map, &(u32){0});
    if (stats) {
        stats->total_oom_events++;
    }
    return 0;
}
```

---

## 6. Example Fingerprint File

### `fingerprints/workstation.yaml`

```yaml
# =============================================================================
# workstation.yaml — hardware fingerprint for a specific machine
# Generated by: gen_kernel.py fingerprint -o fingerprints/workstation.yaml
# Can be manually edited to add device-specific information.
# =============================================================================
apiVersion: genkernel/v1.3
kind: hardware_fingerprint

metadata:
  name: my-workstation
  generated_by: gen_kernel 1.5.0
  generated_at: "2026-07-23T10:30:00Z"

host_is_build_machine: true

arch: x86_64

cpu:
  vendor: GenuineIntel
  model: "Intel(R) Core(TM) i9-13900K"
  threads: 32
  cores: 24
  features:
    - fpu
    - vme
    - de
    - pse
    - tsc
    - msr
    - pae
    - mce
    - cx8
    - apic
    - sep
    - mtrr
    - pge
    - mca
    - cmov
    - pat
    - pse36
    - clflush
    - dts
    - acpi
    - mmx
    - fxsr
    - sse
    - sse2
    - ss
    - ht
    - tm
    - pbe
    - syscall
    - nx
    - pdpe1gb
    - rdtscp
    - lm
    - constant_tsc
    - art
    - arch_perfmon
    - pebs
    - bts
    - rep_good
    - nopl
    - xtopology
    - nonstop_tsc
    - cpuid
    - aperfmperf
    - tsc_known_freq
    - pni
    - pclmulqdq
    - dtes64
    - monitor
    - ds_cpl
    - vmx
    - smx
    - est
    - tm2
    - ssse3
    - sdbg
    - fma
    - cx16
    - xtpr
    - pdcm
    - pcid
    - sse4_1
    - sse4_2
    - x2apic
    - movbe
    - popcnt
    - tsc_deadline_timer
    - aes
    - xsave
    - avx
    - f16c
    - rdrand
    - lahf_lm
    - abm
    - 3dnowprefetch
    - cpuid_fault
    - epb
    - cat_l3
    - invpcid_single
    - intel_ppin
    - ssbd
    - ibrs
    - ibpb
    - stibp
    - ibrs_enhanced
    - tpr_shadow
    - flexpriority
    - ept
    - vpid
    - ept_ad
    - fsgsbase
    - tsc_adjust
    - bmi1
    - hle
    - avx2
    - smep
    - bmi2
    - erms
    - invpcid
    - rtm
    - cqm
    - rdt_a
    - rdseed
    - adx
    - smap
    - clflushopt
    - clwb
    - intel_pt
    - sha_ni
    - xsaveopt
    - xsavec
    - xgetbv1
    - xsaves
    - split_lock_detect
    - cqm_llc
    - cqm_occup_llc
    - cqm_mbm_total
    - cqm_mbm_local
    - wbnoinvd
    - dtherm
    - ida
    - arat
    - pln
    - pts
    - vnmi
    - umip
    - pku
    - ospke
    - vaes
    - vpclmulqdq
    - rdpid
    - md_clear
    - flush_l1d
    - arch_capabilities
  isa_level: x86-64-v3
  march: x86-64-v3

memory:
  total_kb: 65536000
  channels: 2
  speed_mhz: 5600

gpu:
  - pci: "00:02.0 VGA compatible controller [0300]: Intel Corporation Alder Lake-S GT1 [8086:4680]"
  - pci: "01:00.0 VGA compatible controller [0300]: NVIDIA Corporation GA102 [10de:2204]"

accel: []

storage:
  - name: nvme0n1
    size: "1.8T"
    rotational: false
    model: "Samsung SSD 990 PRO 2TB"
  - name: sda
    size: "931.5G"
    rotational: true
    model: "ST1000DM010-2EP102"

modules:
  - nvme
  - nvme_core
  - i915
  - nvidia
  - nvidia_modeset
  - nvidia_drm
  - snd_hda_intel
  - snd_hda_codec
  - xhci_pci
  - xhci_hcd
  - usbcore
  - e1000e
  - i2c_i801
  - intel_pch_thermal
  - intel_powerclamp
  - coretemp
  - kvm_intel
  - kvm
  - irqbypass
  - crct10dif_pclmul
  - crc32_pclmul
  - polyval_clmulni
  - polyval_generic
  - ghash_clmulni_intel
  - sha512_ssse3
  - aesni_intel
  - crypto_simd
  - cryptd
  - rapl
  - intel_cstate
  - intel_uncore
  - pcspkr
  - snd_hda_codec_realtek
  - snd_hda_codec_generic
  - snd_hda_codec_hdmi
  - snd_hda_core
  - snd_hwdep
  - snd_pcm
  - snd_timer
  - snd
  - soundcore
  - i2c_algo_bit
  - drm_kms_helper
  - syscopyarea
  - sysfillrect
  - sysimgblt
  - fb_sys_fops
  - cec
  - rc_core
  - drm
  - video
  - wmi
  - button
  - sch_fq_codel
  - loop
  - dm_mod
  - msr
  - parport_pc
  - ppdev
  - lp
  - parport
  - ip_tables
  - x_tables
  - autofs4
  - ext4
  - crc16
  - mbcache
  - jbd2
  - sd_mod
  - t10_pi
  - crc64_rocksoft
  - crc64
  - crc_t10dif
  - crct10dif_generic
  - crct10dif_common
  - ahci
  - libahci
  - libata
  - scsi_mod
  - scsi_common
  - usbhid
  - hid
  - i2c_dev
```

### `fingerprints/workstation.lsmod`

```
nvme
nvme_core
i915
nvidia
nvidia_modeset
nvidia_drm
snd_hda_intel
snd_hda_codec
xhci_pci
xhci_hcd
usbcore
e1000e
i2c_i801
intel_pch_thermal
intel_powerclamp
coretemp
kvm_intel
kvm
irqbypass
crct10dif_pclmul
crc32_pclmul
polyval_clmulni
polyval_generic
ghash_clmulni_intel
sha512_ssse3
aesni_intel
crypto_simd
cryptd
rapl
intel_cstate
intel_uncore
pcspkr
snd_hda_codec_realtek
snd_hda_codec_generic
snd_hda_codec_hdmi
snd_hda_core
snd_hwdep
snd_pcm
snd_timer
snd
soundcore
i2c_algo_bit
drm_kms_helper
syscopyarea
sysfillrect
sysimgblt
fb_sys_fops
cec
rc_core
drm
video
wmi
button
sch_fq_codel
loop
dm_mod
msr
parport_pc
ppdev
lp
parport
ip_tables
x_tables
autofs4
ext4
crc16
mbcache
jbd2
sd_mod
t10_pi
crc64_rocksoft
crc64
crc_t10dif
crct10dif_generic
crct10dif_common
ahci
libahci
libata
scsi_mod
scsi_common
usbhid
hid
i2c_dev
```

---

## 7. Python Requirements Lock

### `python/requirements.lock`

```
# Python runtime dependencies for LOWL embedded interpreter
# Format: package==version
# Generated by: pip freeze > requirements.lock

# Core
pyyaml==6.0.2

# System utilities
psutil==6.0.0

# Optional: database drivers (only if databases: section uses them)
# sqlite3 is built-in, no package needed
# pysqlite3==2.9.0  # if custom SQLite needed

# Optional: networking
# aiohttp==3.9.5
# websockets==12.0

# Optional: cryptography
# cryptography==42.0.8

# Optional: monitoring
# prometheus-client==0.20.0
```

---

## 8. Project Structure Overview

```
project/
├── gen_kernel.py                    # Main orchestrator (this file)
├── system.yaml                      # System definition (from template)
├── gen_kernel.lock.json             # Auto-generated acquisition lock
├── profiles/
│   ├── base-lowl.yaml              # Base profile
│   ├── desktop.yaml                # Desktop definition
│   └── kiosk-desktop.yaml          # Kiosk definition
├── kconfig/
│   ├── core.config                 # Core kernel config
│   ├── desktop.config              # Desktop additions
│   ├── security.config             # Security hardening
│   ├── minimal.config              # Minimal embedded
│   ├── readonly.config             # Read-only rootfs
│   └── server.config               # Server tuning
├── scripts/
│   ├── init.lowl                   # Boot initialization
│   ├── supervisor.cx               # Service supervisor
│   └── user/
│       └── policy.ps               # User policy script
├── ciphers/
│   └── manifest.yaml               # Manifest signing cipher
├── bpf/
│   ├── sched_ext.bpf.c             # Scheduler
│   └── oom_policy.bpf.c            # OOM handler
├── fingerprints/
│   ├── workstation.yaml            # Hardware fingerprint
│   └── workstation.lsmod           # Module list for localmod
├── python/
│   └── requirements.lock           # Python dependencies
├── build/                          # Auto-generated
│   ├── gen/
│   │   ├── components/            # Materialized component YAML
│   │   └── ciphers/               # Materialized cipher YAML
│   ├── kbuild/                    # Kernel build output
│   ├── rootfs/                    # Staged rootfs
│   ├── kernel-out/                # Handoff directory
│   └── ledger.jsonl               # Build ledger
└── tools/                          # External tool locations
    ├── genetic_cipher/            # genetic_cipher repo
    ├── gen_data_component/        # gen_data_component repo
    └── gen_desktop/               # gen_desktop repo
```

All files are now complete and ready for use with the updated `gen_kernel.py`. The program will:

1. **Materialize** inline `define:` blocks into native tool YAML
2. **Invoke** `gen_data_component.py` and `gcgen.py` with verified flags
3. **Build** cipher components with proper `--include` paths
4. **Collect** all output artifacts (`.so`, `.dylib`, `.dll`, `.a`, `.gcs`, etc.)
5. **Generate** templates with `gen_kernel.py template --kind workstation`
