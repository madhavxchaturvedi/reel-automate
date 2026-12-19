# Lava Tab S91 (LT4901) — Complete Restriction Removal & Custom OS Guide

![Device](https://img.shields.io/badge/Device-Lava%20Tab%20S91%20(LT4901)-blue)
![Chipset](https://img.shields.io/badge/SoC-MediaTek%20Helio%20G85%20(MT6768)-orange)
![Android](https://img.shields.io/badge/Target%20OS-Android%2015%20(LineageOS%2022.2%20GSI)-green)
![Platform](https://img.shields.io/badge/Host%20OS-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)

A complete, self-contained guide for **Lava Tab S91 (LT4901)** owners who want to remove pre-installed device-admin restrictions (`com.halo.agent.lt4901_p`) and reclaim full control of their hardware—either **without flashing** (zero brick risk) or by **replacing the stock system with clean Android 15 (LineageOS 22.2 GSI)**.

> [!CAUTION]
> **Ownership & Authorization:** Follow this guide **only** on hardware that you personally own and are legally authorized to modify. Do not attempt these steps on managed organizational property that does not belong to you.

---

## Table of Contents

1. [Which Path Should You Choose?](#1-which-path-should-you-choose)
2. [Device & Partition Facts](#2-device--partition-facts)
3. [Path A — Soft Bypass & App Setup (No Flashing)](#3-path-a--soft-bypass--app-setup-no-flashing)
   - [Fixing Aurora Store: `no app details for package`](#fixing-aurora-store-no-app-details-for-package)
4. [Path B — Full OS Replacement (LineageOS 22.2 GSI)](#4-path-b--full-os-replacement-lineageos-222-gsi)
   - [Phase 0: Safety First — Back Up Data & Stock Partitions (`mtkclient`)](#phase-0-safety-first--back-up-data--stock-partitions-mtkclient)
   - [Phase 1: Prepare Your PC & Tablet](#phase-1-prepare-your-pc--tablet)
   - [Phase 2: Enter Fastboot & Unlock the Bootloader](#phase-2-enter-fastboot--unlock-the-bootloader)
   - [Phase 3: Boot into `fastbootd` (Userspace Fastboot)](#phase-3-boot-into-fastbootd-userspace-fastboot)
   - [Phase 4: Resize `system_a` & Flash LineageOS](#phase-4-resize-system_a--flash-lineageos)
   - [Phase 5: Wipe & First Boot](#phase-5-wipe--first-boot)
   - [Phase 6: Post-Install Checks & Essential Fixes](#phase-6-post-install-checks--essential-fixes)
5. [Troubleshooting & Recovery](#5-troubleshooting--recovery)
6. [Repository Structure](#6-repository-structure)

---

## 1. Which Path Should You Choose?

```mermaid
flowchart TD
    Start["Lava Tab S91 (LT4901)"] --> Q1{"Want zero brick risk & keep stock OS?"}
    Q1 -->|Yes| PathA["Path A: Soft Bypass + Aurora Store / F-Droid"]
    Q1 -->|No, want a clean OS / Play Store| Backup["Phase 0: Dump Stock Partitions via mtkclient"]
    Backup --> Q2{"Need Google Play Store?"}
    Q2 -->|No - Privacy & Lightweight| PathB1["Path B1: LineageOS 22.2 VANILLA (3 GB)"]
    Q2 -->|Yes - Google Apps| PathB2["Path B2: LineageOS 22.2 GAPPS (3.5 GB) + Play Protect Fix"]
```

| Feature | Path A: Soft Bypass (Stock OS) | Path B1: LineageOS VANILLA | Path B2: LineageOS GAPPS |
| :--- | :--- | :--- | :--- |
| **Brick Risk** | None | Low (if backed up first) | Low (if backed up first) |
| **Wipes Tablet Data?** | Yes (Factory Reset) | Yes | Yes |
| **Removes MDM Permanently?** | No (returns on factory reset) | Yes | Yes |
| **Google Play Store** | Disabled (use Aurora Store) | Not included (use Aurora / microG) | Included (needs Play Protect step) |
| **Banking / Play Integrity** | Usually works | Fails without Magisk + PIF | Fails without Magisk + PIF |
| **Bluetooth A2DP Fix Needed?** | No | Yes (1-command fix) | Yes (1-command fix) |

---

## 2. Device & Partition Facts

| Property | Value |
| :--- | :--- |
| **Model** | Lava Tab S91 (`LT4901`) |
| **SoC** | MediaTek Helio G85 (`MT6768` / `MT6769`) |
| **Stock Android** | Android 15 (`AP3A.240905.015.A2`) |
| **Partition Scheme** | **A/B** with dynamic partitions (`super` = `9.6 GB`, active slot `a`) |
| **Pre-installed MDM Agent** | `com.halo.agent.lt4901_p` (Device-Admin; blocks factory reset & safe boot) |
| **Bootloader Fastboot ID** | `VID_0E8D` / `PID_201C` |
| **Userspace `fastbootd` ID** | `VID_18D1` / `PID_4EE0` |
| **Recommended GSI Format** | **Android 15, `arm64`, `A/B`, `EXT4`** *(never use `EROFS`, `arm32`, or `A-only`)* |

> [!WARNING]
> **No Official Stock Firmware:** Lava does not publish public stock firmware packages for the `LT4901`. Always complete **Phase 0 (Backup)** before unlocking or flashing so you have your own recovery dump.

---

## 3. Path A — Soft Bypass & App Setup (No Flashing)

This method keeps the stock Android OS intact (zero brick risk) by resetting the tablet, completing initial setup inside **Safe Mode**, and disabling **Google Play Store** before the cloud policy can re-provision.

> [!IMPORTANT]
> **Back Up First:** Step 1 performs a factory reset and erases all data currently on the tablet. Back up anything you want to keep before starting.

### Step 1: Factory Reset via Recovery Mode
1. **Power off** the tablet completely (hold the **Power** button if needed until it shuts down).
2. Press and hold **Power + Volume Up** together.
3. Release **Power** while continuing to hold **Volume Up** until the boot menu appears.
4. Use **Volume Up** to highlight **Recovery Mode**, then press **Volume Down** to select it.
5. In Recovery Mode, use **Volume Down** to highlight **Wipe data/factory reset** and press **Power** to confirm.
6. Use **Volume Down** to select **Factory data reset** and press **Power** to confirm.
7. When **Reboot system now** appears, press **Power** to restart the tablet.

### Step 2: Boot into Safe Mode at the Welcome Screen
1. When the tablet boots to the initial **Welcome** screen, **do not** tap Start or proceed with setup yet.
2. Press and hold the **Power** button until the power menu (**Restart**, **Power off**, **Emergency**) appears.
3. **Press and hold** (do not just tap) **Restart** on the screen until the **Reboot to safe mode** prompt appears, then tap **OK**.

### Step 3: Complete Initial Setup in Safe Mode
1. Confirm the **Safe mode** label is visible on the screen.
2. Tap **Start**, skip connecting to a mobile network, and connect to **Wi-Fi**.
3. Wait while the tablet finishes its initial setup check in Safe Mode.
4. When prompted to copy apps & data, tap **Don't copy** and **skip** the Google account sign-in (you can configure apps later).
5. Tap **Skip** / **Skip anyway** on any remaining prompts, tap **More → Accept → Next**, choose your default search engine, and finish setup to reach the home screen.

### Step 4: Disable Google Play Store & Exit Safe Mode
1. As soon as you reach the home screen, **immediately** press and hold the **Google Play Store** icon and tap **Disable** before it activates in the background.
2. Restart the tablet normally to exit Safe Mode.

### Step 5: Verify Restrictions Are Removed
1. After rebooting into normal mode, open **Settings → Apps / Security → Device Admin Apps** and verify that **Device Policy** is no longer active.
2. *(Optional)* Enable **Developer Options** (**Settings → About tablet → tap Build number 7×**) and toggle **USB debugging** if you want ADB access.

> [!CAUTION]
> **Do NOT Re-enable Google Play Store:** The device's management policy is tied to cloud provisioning. Re-enabling Google Play Store (or factory resetting without repeating Safe Mode) will re-apply the restrictions.

### Step 6: Install Apps Safely (Aurora Store, F-Droid, Obtainium)
Since the Play Store stays disabled, use open-source app clients instead:
1. Open the built-in browser and download the **[Aurora Store](https://f-droid.org/packages/com.aurora.store/)** APK (allow **Install unknown apps** for the browser when prompted).
2. Open Aurora Store and choose **Anonymous** login (or a secondary Google account if preferred).
3. Search for and install your everyday apps directly from Aurora Store.
4. *(Optional)* Also install **[F-Droid](https://f-droid.org/)** and **[Obtainium](https://github.com/ImranR98/Obtainium)** for open-source apps and direct GitHub updates.

### Fixing Aurora Store: `no app details for package`
If Aurora Store works initially and later shows **`no app details for package: <app name>`**, your session token is stale or rate-limited. Fix it safely without resetting the tablet:

1. **Clear App Storage:** Go to **Settings → Apps → Aurora Store → Storage → Clear Cache** and **Clear Data**.
2. **Re-login:** Open Aurora Store and sign in with **Anonymous** mode.
   - *If Anonymous mode is temporarily rate-limited by Google, switch to a secondary/throwaway Google account instead of your primary account.*
3. **Update Aurora Store:** Older versions break whenever Google changes Play Store API endpoints. Install the latest stable build from F-Droid.
4. **Check VPN / Private DNS:** Temporarily disable any ad-blocking DNS or VPN that may block Google API endpoints.

---

## 4. Path B — Full OS Replacement (LineageOS 22.2 GSI)

> [!CAUTION]
> **Proceed at Your Own Risk:** Flashing a custom OS and unlocking the bootloader **voids your warranty**, shows an **"orange state"** warning on every boot, and carries a risk of **bricking your tablet** if steps or partitions are mishandled. Because Lava provides no official stock firmware for the `LT4901`, you are solely responsible for any damage or data loss—complete **Phase 0 (Backup)** before proceeding, or use **Path A** if you want zero brick risk.

### Phase 0: Safety First — Back Up Data & Stock Partitions (`mtkclient`)

> [!IMPORTANT]
> Unlocking the bootloader **erases all user data**. Back up your photos, documents, and files to your computer or cloud storage first.

Because Lava provides no public stock firmware, create a read-only backup of your stock partitions using **[mtkclient](https://github.com/bkerler/mtkclient)** in BROM mode before making any changes:

1. Install `mtkclient` on your PC following its repository instructions.
2. Power the tablet **completely off** (hold Power for ~12 seconds if needed).
3. Hold **Volume Up + Volume Down** together and plug in the USB-C cable to enter **BROM mode**.
4. Dump your critical partitions (read-only):
   ```bash
   python mtk.py r boot_a,vbmeta_a,vendor_boot_a,super backup/boot.img,backup/vbmeta.img,backup/vendor_boot.img,backup/super.img
   ```
5. Store `backup/` somewhere safe.

> [!CAUTION]
> **Never erase or overwrite `preloader` or `lk`** with `mtkclient`. Modifying the preloader is the primary cause of hard-bricking MediaTek devices.

---

### Phase 1: Prepare Your PC & Tablet

- **Tablet:** Charge battery above **60%**, remove any SIM/microSD cards, and use a reliable **data-capable USB-C cable** (not a charge-only cable).
- **GSI Image:** Download an **Android 15 `arm64` `A/B` `EXT4`** LineageOS 22.2 GSI (for example from `MisterZtr/LineageOS_gsi`):
  - **VANILLA** (~2.44 GiB extracted) — No Google apps, smallest footprint.
  - **GAPPS** (~3.1 GiB extracted) — Includes Google Play Store & Play Services.
  - Extract the `.7z` archive to obtain the `.img` file. *(Do **not** use `EROFS` images; the stock `MT6768` kernel lacks `EROFS` support.)*

<details>
<summary><b>Windows 10 / 11 Setup</b></summary>

1. Download [Android Platform Tools](https://developer.android.com/tools/releases/platform-tools) (`adb.exe`, `fastboot.exe`).
2. Install Python 3.9+ and install the `pyusb` fallback dependencies (needed if Windows `fastboot.exe` cannot see the MTK bootloader):
   ```powershell
   python -m pip install pyusb libusb-package
   ```
3. Download [Zadig](https://zadig.akeo.ie/) (WinUSB driver binder) and optionally the [Google USB Driver](https://dl.google.com/android/repository/usb_driver_r13-windows.zip) for `fastbootd`.

</details>

<details>
<summary><b>macOS / Linux Setup</b></summary>

1. Install Platform Tools:
   - **macOS:** `brew install android-platform-tools`
   - **Ubuntu/Debian:** `sudo apt install android-sdk-platform-tools`
2. *(Optional fallback)* Install Python `pyusb` dependencies:
   ```bash
   python3 -m pip install pyusb libusb-package
   ```
3. No Zadig driver binding is required on macOS or Linux.

</details>

---

### Phase 2: Enter Fastboot & Unlock the Bootloader

1. Power the tablet **fully off**.
2. Hold **Volume Down + Power** until the fastboot screen appears.
   - *Alternative:* Hold **Power + Volume Up** to open the boot menu, select **Fastboot** with Volume Down, and confirm with Power.
3. Verify the connection:
   ```bash
   fastboot devices
   ```
   - **Windows Driver Note:** If the device shows as missing a driver (`VID_0E8D&PID_201C`), open **Zadig** as Administrator → **Options → List All Devices** → select **Android (`0E8D 201C`)** → install **WinUSB**.
   - **If `fastboot` still prints nothing or hangs at `< waiting for any device >`:** Use the included [`tools/fb2.py`](tools/fb2.py) client:
     ```bash
     python tools/fb2.py "getvar:unlocked"
     ```
     > **Important:** Never run `getvar:all` in bootloader mode—it omits the final `OKAY` packet and wedges the USB pipe. If it hangs, unplug and replug the USB cable.

4. **Unlock the bootloader:**
   Standard `fastboot flashing unlock` is refused on this unit. Use the MediaTek unlock command instead:
   ```bash
   fastboot oem unlock-go
   ```
   Or using the included [`tools/fb2.py`](tools/fb2.py) / [`tools/fb_unlock.py`](tools/fb_unlock.py) fallback:
   ```bash
   python tools/fb2.py "oem unlock-go"
   ```
5. Verify unlock status (must return `unlocked: yes`):
   ```bash
   fastboot getvar unlocked
   ```

> [!WARNING]
> Do **not** proceed to flashing if `unlocked` does not report `yes`.

---

### Phase 3: Boot into `fastbootd` (Userspace Fastboot)

Because `system` is a logical partition inside `super`, the bootloader cannot flash it directly—you must enter **`fastbootd`**:

1. Reboot from bootloader fastboot into `fastbootd`:
   ```bash
   fastboot reboot fastboot
   ```
   *(If the tablet lands in recovery instead, run `adb reboot fastboot`.)*
2. Wait 10–20 seconds and confirm `fastbootd` is active:
   ```bash
   fastboot devices
   ```
   The device now enumerates as `18D1:4EE0`, where standard `fastboot` works reliably on all operating systems.

---

### Phase 4: Resize `system_a` & Flash LineageOS

The stock `system_a` partition is only `886 MB`, which is too small for a GSI. Resize it inside `fastbootd` before flashing:

#### Option 1: LineageOS VANILLA (~2.44 GiB)
```bash
fastboot resize-logical-partition system_a 3000000000
fastboot flash system path/to/LineageOS-22.2-VANILLA-EXT4-GSI.img
```

#### Option 2: LineageOS GAPPS (~3.1 GiB)
```bash
fastboot resize-logical-partition system_a 3500000000
fastboot flash system path/to/LineageOS-22.2-GAPPS-EXT4-GSI.img
```
*If `resize-logical-partition` reports `"not enough space"`, free space from `super` by removing the stock `product_a` logical partition first (do **not** delete `vendor_a`, `system_ext_a`, or `*_dlkm_a`):*
```bash
fastboot delete-logical-partition product_a
fastboot resize-logical-partition system_a 3500000000
```

---

### Phase 5: Wipe & First Boot

Wipe `userdata` and `metadata`, then reboot:
```bash
fastboot -w
fastboot reboot
```
> *"File system type raw not supported"* during `fastboot -w` is normal—the erase still succeeds.

**First boot takes 5–10 minutes** (`dex2oat` optimization). Wait patiently until the LineageOS setup wizard appears.

---

### Phase 6: Post-Install Checks & Essential Fixes

1. **Confirm MDM Removal:**
   Go to **Settings → Apps** and search for `Halo`. It should be gone. If a stub remains from `product`, enable **Developer Options → USB debugging** and remove it for user 0:
   ```bash
   adb shell pm uninstall --user 0 com.halo.agent.lt4901_p
   ```

2. **Fix Bluetooth A2DP Audio (Important for MT6768 GSIs):**
   If Bluetooth headphones connect but audio keeps playing from the tablet speaker, disable the system-wide BT HAL so the BT stack uses the MTK vendor HAL:
   - Go to **Settings → Phh Treble Settings → Audio** and turn **OFF** **Use System Wide BT HAL**, **or** run via ADB:
     ```bash
     adb root
     adb shell setprop persist.bluetooth.system_audio_hal.enabled false
     adb shell cmd bluetooth_manager disable
     adb shell cmd bluetooth_manager enable
     ```

3. **Certify Google Play Protect (GAPPS builds only):**
   If Play Store warns *"Device is not Play Protect certified"*:
   - Get your Android ID:
     ```bash
     adb shell settings get secure android_id
     ```
   - Register the ID at [google.com/android/uncertified](https://www.google.com/android/uncertified/).
   - Wait a few minutes, clear **Google Play Store** storage (**Settings → Apps → Google Play Store → Storage → Clear data**), and reboot.

4. **Play Integrity Caveat:**
   An unlocked bootloader + GSI fails Play Integrity / SafetyNet by default, which can affect banking apps or DRM-protected HD streaming. Passing it requires Magisk + a Play Integrity Fix module (advanced setup).

---

## 5. Troubleshooting & Recovery

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `fastboot devices` empty in bootloader | Windows WinUSB enumeration quirk on `0E8D:201C` | Bind **WinUSB** with Zadig and use `python tools/fb2.py`, or reboot to `fastbootd` |
| `getvar:all` hangs / wedges USB | MTK bootloader omits final `OKAY` | Unplug and replug USB cable; never run `getvar:all` in bootloader mode |
| `flashing unlock` refused | OEM-unlock toggle disabled | Use `fastboot oem unlock-go` or `python tools/fb_unlock.py` |
| `flash system` says `"image too large"` | Forgot to resize `system_a` | Run `fastboot resize-logical-partition system_a` in `fastbootd` |
| Boots straight back to fastboot after flash | AVB / `vbmeta` verification rejected GSI | Flash stock `vbmeta` with `--disable-verity --disable-verification` |
| Bootloop on LineageOS | Incompatible GSI (`EROFS` / `A-only` / `arm32`) | Re-enter `fastbootd` and flash an **Android 15 `arm64` `A/B` `EXT4`** GSI |
| Bricked / no fastboot access | Corrupted boot/vbmeta | Enter **BROM mode** (`Vol Up + Vol Down + USB`) and restore your Phase 0 `mtkclient` backup |

---

## 6. Repository Structure

```text
.
├── README.md              # Complete restriction-removal & LineageOS GSI guide
└── tools/
    ├── fb2.py             # Single-command pyusb fastboot fallback (0E8D:201C)
    └── fb_unlock.py       # Automated pyusb bootloader unlock ladder
```
