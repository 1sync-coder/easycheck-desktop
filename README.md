# EasyCheck for Windows and Mac

Highlight text in any app (a Messenger reply, a Facebook post, an email, a Word doc), press
**Ctrl + Shift + G**, and EasyCheck shows a grammar check.

**Download:** [easycheckapp.com/download](https://easycheckapp.com/download)

- Red strikethrough = removed, green = added, with a short note for each change
- **Replace** (or Enter) pastes the corrected text over your selection; **Copy** puts it on your clipboard
- **Style** rewrites the text as polished, professional, casual, concise, friendly or confident
- **Suggest a reply** answers a message you received
- **Grammar quiz** (Pro and Team): five quick questions, and a wrong answer shows the right one and why
- Works with English, Tagalog and Taglish, and never translates your text
- Runs quietly in the Windows system tray or the Mac menu bar (green check icon)

This repository is the desktop app. It needs an EasyCheck account: corrections, plans and
limits are handled by the EasyCheck service, which isn't part of this repository.

## Privacy

- The text you check goes to the EasyCheck service, which passes it to Anthropic's Claude to correct it.
  Neither the text nor the correction is stored.
- The app holds no secret keys. `service_config.json` contains only public addresses and
  Supabase's public ("publishable") key.
- Your sign-in is encrypted for your Windows user, or kept in the Mac Keychain.
- EasyCheck copies the selection through the clipboard and then puts your previous clipboard text back.
  Anything that isn't text on the clipboard (such as a copied image) is replaced.

## Settings

Click the green icon. Changes take effect at once.

- **Account:** sign in to see your plan, corrections left and reset date
- **Preferred writing style:** what the shortcut uses every time
- **Shortcut:** click it, then press the new keys
- **Start when Windows starts** / **Start when you sign in to your computer** (Mac)

## Build it yourself

**Windows** (Python 3.10+ and [Inno Setup](https://jrsoftware.org/isinfo.php) 6.3+):

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

**Mac** (Python 3.10+ from python.org):

```bash
bash build-mac.sh
```

**Tests:** `python -m unittest discover -s tests`

The GitHub Actions workflow builds the Windows installer on every push and attaches it to
each release tag (`v1.0.1` and so on).

## Notes

- If the shortcut does nothing inside a program that runs as Administrator, run EasyCheck as Administrator too.
- On a Mac, allow EasyCheck under System Settings > Privacy & Security > **Accessibility**,
  or the shortcut and copy/paste won't work.
- Builds aren't code-signed yet, so Windows SmartScreen and macOS warn the first time.
  On Windows click **More info → Run anyway**; on a Mac use **Open Anyway** in Privacy & Security.
- Installed apps only accept updates whose signature matches the publisher in `service_config.json`.

## Code signing policy

Windows releases are to be signed with free code signing provided by
[SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org)
(application pending; until then, releases are unsigned).

- Every signed file is built by this repository's [GitHub Actions workflow](.github/workflows/build.yml)
  from the source code here, and each release is approved by hand before it's signed.
- Committers and reviewers: [@1sync-coder](https://github.com/1sync-coder)
- Approvers: [@1sync-coder](https://github.com/1sync-coder)
- Changes from anyone else come as pull requests and are reviewed before they're merged.

**Privacy policy:** EasyCheck sends text to the EasyCheck service only when you press its shortcut
or one of its buttons. See [PRIVACY.txt](PRIVACY.txt), which the installer shows before
installing, and the full [privacy policy](https://easycheckapp.com/privacy). The service uses
Anthropic's Claude to correct text and Supabase for sign-in.

## License

The code is under the [MIT license](LICENSE).

**Trademarks:** "EasyCheck" and the EasyCheck logo are trademarks and are not covered by the
MIT license. You may build and change this code, but a copy you share must not be called
EasyCheck or use the EasyCheck logo, and must not suggest that it comes from EasyCheck.
