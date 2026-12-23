<p align="center">
  <img src="https://github.com/nithingowda/catchup_for_dispatcharr/blob/main/logo.png" alt="Catch-up for Dispatcharr logo" width="128">
</p>

# Catch-up for Dispatcharr

A [Dispatcharr](https://github.com/Dispatcharr/Dispatcharr) plugin that adds catch-up TV to your M3U links and Xtream Codes (XC) login, for every channel whose provider has recordings.

Dispatcharr supports catch-up for Xtream providers, but not in its `/output/m3u` link. For M3U providers, it saves the catch-up tags but doesn't use them. This plugin fills both gaps.

> Catch-up plays recordings stored by your provider. This plugin doesn't record anything, so channels without provider recordings can't get catch-up.
 
## Features

- Adds catch-up to `/output/m3u`, `get.php` and the XC login.
- Works with your existing links and login. No extra port or service.
- Channels without DRM need no changes, and live TV keeps its Stream Profile.
- Uses catch-up from a backup stream without DRM when the first stream has none.
- Keeps extra details in the M3U links, such as `tvg-language`, `tvg-country` and `tvg-type`.
- Catch-up links in the playlist point to Dispatcharr, not to your provider.
- Shows how many channels have catch-up, and why others were skipped.
- Makes no changes to Dispatcharr's files or database.
- If anything goes wrong while tags are added, players get Dispatcharr's normal output.

## What works where

| Channel type | `/output/m3u` | `get.php` | XC login |
|---|---|---|---|
| Xtream provider with catch-up | Yes | Yes (built into Dispatcharr) | Yes (built into Dispatcharr) |
| M3U provider, no DRM | Yes | Yes | Yes |
| M3U provider, DRM (`.mpd`) | Yes, with Redirect | Yes, with Redirect | No |

An XC login can't carry DRM details, so use an M3U link for DRM channels.

## Requirements

- Dispatcharr with plugin support. Tested with v0.35.0.
- A provider that keeps recordings and marks them in its playlist or Xtream account.
- A player that supports catch-up.
- For DRM channels: [Kodi DRM Passthrough for Dispatcharr](https://github.com/nithingowda/Kodi-DRM-Passthrough-for-Dispatcharr), and a player that supports the stream's DRM.

## Install

1. Download the plugin zip.
2. In Dispatcharr, open **Plugins** and import the zip.
3. Enable **Catch-up for Dispatcharr**. It starts running straight away.
4. In **Settings > EPG Settings**, set **Minimum guide history** and **Default days back** to the number of catch-up days your provider offers, for example 7.
5. Reload the playlist in your player.

Step 4 matters because players start catch-up from past programmes in the guide. The guide fills up over the following days.

To update, import the new zip, confirm the overwrite, wait about a minute, then reload the playlist.

## DRM channels

1. Put the DRM stream **first** in the channel.
2. Set the channel's **Stream Profile** to **Redirect**.
3. Keep Kodi DRM Passthrough running, because catch-up uses the same DRM tags as live TV.

## Supported catch-up tags

| Tag in the provider's playlist | Support |
|---|---|
| `catchup="default"` with `catchup-source` | Yes |
| `catchup="append"` with `catchup-source` | Yes |
| `catchup="shift"` | Yes |
| `timeshift` and `tvg-rec` | Yes |
| `catchup-days` and `catchup-correction` | Yes |
| Flussonic, `xc` and `vod` types on M3U accounts | No |
| Catch-up tags in the `#EXTM3U` header | No, Dispatcharr drops them on import |

## Buttons

| Button | What it does |
|---|---|
| **Run** / **Stop** | Starts or stops adding catch-up. It stays stopped until you press Run, even after a restart. |
| **Check channels (optional)** | Updates the messages on the plugin page after you change channels or guide settings. |

## Check that it works

```bash
curl -s 'http://<dispatcharr-address>:9191/output/m3u' | grep -c 'catchup="default"'
```

This shows how many channels have catch-up in your playlist.

## Troubleshooting

| Problem | What to do |
|---|---|
| No recordings at the provider | Add a stream for that channel from a provider that has catch-up. |
| DRM catch-up skipped: not on Redirect | Set the channel's Stream Profile to **Redirect**. |
| DRM catch-up skipped: DRM stream is not first | Move the DRM stream to the top of the channel. |
| Address contains a provider login | Catch-up would show that login to the player. If that's fine for you, set the channel to **Redirect**. |
| Catch-up is turned off in Dispatcharr | Turn on **Enable Catchup** in **Settings > System Settings**. |
| The guide has no past programmes | Check the two EPG settings in step 4 and wait for the guide to fill up. |
| Every channel shows catch-up in the player | Check the player's own catch-up setting for that playlist. |

## Limitations

- **M3U providers are opened directly.** For these channels, Dispatcharr sends the player to the provider's catch-up address, so the player must be able to reach it.
- **Unofficial hooks.** Dispatcharr has no plugin hooks for these features, so the plugin wraps a few of its functions while it runs. A future Dispatcharr update could stop catch-up from appearing.

## Security

Dispatcharr's `/output/m3u` link has no password, so anyone who can open it can also play catch-up for the channels in it. Limit access in Dispatcharr's Network Access settings, and don't share your playlist files.

When catch-up plays from an M3U provider, the player sees the provider's address. If the plugin detects a login in that address, it skips the channel unless you set it to Redirect.

## Uninstall

Uninstall the plugin from its page in Dispatcharr, then restart Dispatcharr to remove its hooks completely.

## Author

Made by [Nithin Gowda](https://github.com/nithingowda).

This is a community plugin. It is not affiliated with or endorsed by Dispatcharr.
