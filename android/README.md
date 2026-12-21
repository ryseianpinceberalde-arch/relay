# Android / ADB setup

Relaydesk controls Android through Android Debug Bridge (ADB). It does not use a normal mobile browser for system-level Android operations.

## USB debugging

1. Install Android Platform Tools on Windows and make `adb` available on PATH, or set `ADB_PATH` in the project `.env`.
2. On the phone, open Settings → About phone and tap Build number repeatedly until Developer options are enabled (the menu wording differs by vendor).
3. Open Developer options, enable USB debugging, connect the phone, unlock it, and accept the RSA authorization prompt for this PC.
4. In Relaydesk, open Phone remote and select Refresh ADB.

## Wireless debugging

On Android 11+, use Developer options → Wireless debugging to pair the PC. From a Windows terminal, use the pairing address and pairing code shown by Android:

```powershell
adb pair PHONE_IP:PAIRING_PORT
adb connect PHONE_IP:CONNECT_PORT
adb devices -l
```

The pairing and connection ports can differ. Keep wireless debugging on a trusted network and disable it afterward.

For older Android versions, connect by USB first and run `adb tcpip 5555`, then disconnect USB and run `adb connect PHONE_IP:5555`.

## scrcpy mirror

Install scrcpy separately, then select the authorized device and press **Launch scrcpy mirror**. The Android screen appears in a native Windows scrcpy window. A regular browser page cannot independently access Android system controls or host that mirror.

## App launch allowlist

Only packages in `.env` `ALLOWED_ANDROID_PACKAGES` can be launched by Relaydesk. For example:

```env
ALLOWED_ANDROID_PACKAGES=com.android.settings,com.android.chrome
```

Package names must be exact. Restart the server after changing the allowlist.
