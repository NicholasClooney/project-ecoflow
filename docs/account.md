# Account ID tool

[Project overview](../README.md)

For an existing trusted ID, a previous successful setup of this same owned
account in ha-ef-ble stores `user_id` locally in its config entry and
`.storage/ef_ble.user_id`; inspect it privately, then enter only the number at
the terminal prompt. Do not paste credentials or that storage file into a report.

On macOS, download, verify, and locally harden the GnoX community account tool:

```sh
uv run ecoflow-account
```

The board also offers this same launcher on first use, only after Keychain
reports a genuinely missing identity and you choose the browser option in an
interactive terminal. Existing identities, denied/locked Keychain access and
noninteractive runs never open it automatically. After using the page, return
to the board's hidden numeric-ID prompt. See [first-use setup](board.md#first-use-identity-setup).

This launcher uses only the Python standard library. It downloads
public HTML into memory, checks the original SHA256, applies the local hardening
described below, then saves a private temporary copy. Verification or hardening
failure writes no page and opens nothing. macOS `open` uses your `.html` file
association: it may open an editor rather than a browser. If so, use your own
trusted browser's **File → Open File** to select the printed, hardened local
file. Do not substitute a newly downloaded or original upstream page.
Download (including interrupted HTTP responses), checksum, hardening, or opening
failures exit unsuccessfully. The launcher accepts no credentials or ID, does not
read browser data, and performs no BLE operation. The temporary directory remains
because opening is asynchronous; after closing the page, delete the directory
printed by the launcher if no longer needed.

The tool is **community software by GnoX, not an official EcoFlow tool**,
recommended by the [ha-ef-ble wiki](https://github.com/rabits/ha-ef-ble/wiki#configuration).
The audited page sends a normal App-account login directly from your browser
to the selected official `https://<region>.ecoflow.com/auth/login` endpoint
and reads `data.user.userId`. It has no external scripts, automatic multi-region
retry, credential logging, or credential storage code; its only localStorage
use is the display theme. Your browser's own password-saving settings still apply.

The original page interpolates runtime API results into HTML. After checking the
original hash, this launcher replaces that result renderer **only in the local
copy**: successful IDs must be ASCII digit strings and are assigned using
`textContent`; errors use a fixed message, never raw server details. The local
transformation also removes the result-template interpolation calls and clears
the password input before invoking the login function. Login exceptions, including
unsupported password encoding before a request, show the same fixed error and
restore the submit button. Upstream password encoding and request behavior are
unchanged. The local region hint directs failures back to the official App;
it does not suggest changing hosts based on hidden server error details.
The password still exists
in browser memory for that request; clearing the field is not memory erasure.
Unexpected replacement counts or a remaining `innerHTML` sink stop the launcher.
The final local file differs from the upstream hash by these reviewed changes;
the recorded hash authenticates the original download before transformation.

In the local page, enter the same account used to bind this P511 in the official
iPhone App. Select that **account's region/host**, not your current location;
the page's Auto option sends email logins to `api.ecoflow.com`, not automatically
to Europe. If the account region is unknown or login fails, stop and confirm
the account details through the official App rather than trying multiple hosts.
Email alone cannot determine the ID; use official account recovery if needed.
Keep credentials and the numeric ID on your own machine: do not send them,
login responses, screenshots, or browser storage to chat. Enter the resulting
ID only at the BLE CLI's hidden prompt. Login confirms the account ID; the
device's matching authentication response is still needed to verify BLE access.
Server or browser changes may still cause failure. No direct iPhone UI for
displaying the ID is claimed. Earlier observations are kept in the
[historical record](validation/2026-12-04-early-trials.md).


The launcher pins [GnoX/gnox.github.io at
`8879f0fb8a6e000a5f97df4d69533dcd32985e82`](https://github.com/GnoX/gnox.github.io/tree/8879f0fb8a6e000a5f97df4d69533dcd32985e82)
and its [user_id.html source](https://github.com/GnoX/gnox.github.io/blob/8879f0fb8a6e000a5f97df4d69533dcd32985e82/user_id.html).
SHA256: `5f7595cc0f28727a44c3f86632ec17ac26f9d2cca6945d2ee63e31d1a91d2b14`.
The fixed tree has no LICENSE/NOTICE, its README contains only the repository
title, and the HTML has no explicit redistribution grant. Therefore this repo
does **not** redistribute that HTML; it supplies the download-and-verify launcher.
The upstream page's attribution remains intact in the downloaded copy.

The [old manual website-login recipe](https://github.com/rabits/ha-ef-ble/wiki#finding-user-id-manually)
is marked obsolete. The shop analytics `user_id` reported in
[issue #130](https://github.com/rabits/ha-ef-ble/issues/130) is not independently
proven equivalent to the App's device-bound ID and is not used by this launcher.
The App-login field is also used by the
[pinned ha-ef-ble login helper](https://github.com/rabits/ha-ef-ble/blob/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1/custom_components/ef_ble/eflib/login.py).
The BLE CLI itself continues to make no account API calls or password prompts.
