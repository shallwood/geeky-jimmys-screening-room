# Run a screening

## Host checklist

1. Sign in to the management console. In Catalogue, scan for new files after copying media. Run the media check separately if you need codec and readiness details.
2. Choose a movie, show, season or episode. Prepare converts files ahead of time without starting a screening. Play starts the selection. Queue adds it to the current room. Use Play history for a saved position.
3. Watch the worker cards for download, conversion and upload progress. Each stage has its own percentage. Two available Macs can prepare different titles. The queue preserves selection order.
4. Open Watch as host for room controls. Give guests the guest link or the stream address and six-digit code. Anyone with the host link can control the room.
5. Check Guest Activity. Host tabs are labelled separately. Mbps is measured delivery over a short interval. Zero can mean a browser is playing from its buffer.

## During playback

| Action | Effect |
| --- | --- |
| Blue host pause | Pauses the room for everyone |
| Green host personal pause | Pauses that host device only |
| Guest pause | Pauses only that viewer |
| Join live | Catches up to the room clock |
| Host seek | Moves the shared position on supported titles |
| Play next | Places a selection after the current item |
| Skip to next | Advances immediately to the next ready title |
| Stop | Clears playback and the queue while keeping the room open |
| End Session | Closes the room and revokes its links and code |

The compact console controls remain available while browsing. Some controls are restricted for basic playback. If the browser blocks autoplay, tap Play. Native fullscreen controls vary by device.

## Quality and subtitles

High keeps compatible source video. Select 720p or 480p to request a smaller shared copy. Your existing video continues while the new copy is built. Auto starts high and can step down when buffering persists. Audio only waits for its own AAC track. The player remembers the preference in browser storage when available.

Subtitles start off. Use the captions control to choose a language. Settings lets the operator choose a default and up to three additional languages. Local text tracks are preferred. For a movie or episode, place a matching file such as `Example.S01E03.en.srt` beside `Example.S01E03.mkv`. PGS and VobSub are image tracks. Supply text captions or configure a provider for missing languages.

## Picture in Picture

While video is playing, tap the small inset rectangle beside fullscreen to float the video. Both host and guest players show this control when the browser supports it. Use the floating window’s return control to get back to the player for queue and room controls. If the browser blocks the switch, exit fullscreen and tap the icon again. Audio-only playback has no floating video.

## Following conversions

The queue and catalogue both show Conversion activity. Each active job has its own title, progress bar, stage and worker when assigned. A 480p or 720p request can appear alongside audio preparation and the next queued video. Transfer speed, encoding rate and estimated stage time appear when available. Progress is per stage, so it can start again when a worker switches from downloading to encoding or uploading.

## Managing cached media

Open **Storage** for disk cards and a searchable, scrollable list of completed copies. All groups start collapsed. Automatic updates preserve which groups you open. Expand a collection or a single TV season to see each file. Main video, audio-only and smaller video versions are separate entries with their own sizes. Actual video dimensions appear as background checks finish. Copies the catalogue cannot identify are grouped separately.

Check **Lock** beside any copy to keep it through restarts and automatic cleanup. Lock each version you want to keep separately. Clearing the checkbox restores the original deadline, so an overdue file can disappear on the next cleanup pass. Delete stays hidden while locked or temporarily protected by playback or preparation. For an unlocked copy, choose **Delete** and confirm the title and version. The booth checks again before removing that file. The original, subtitles, artwork, history and other versions remain. Playing the title again may require preparation.

## Library locations

Go to **Settings → Library locations**. The initial list comes from the booth’s movie and TV mounts. Choose **Add location**, select a mounted directory, browse into the folder and choose Movies or TV shows. Use the folder containing the shows as the TV root. Give each location a unique name. Select **Use this folder**, then **Save and scan**.

You can edit or remove locations before saving. Removing a location leaves the media on disk. A nested location takes precedence over its parent. Removing a nested location makes it part of the parent scan again. **Use default mounts** fills the draft with the original mounts. **Discard edits** returns to the saved list.

The booth saves the list only after a successful scan. An inaccessible folder, an entirely empty catalogue or a conflict with an active or queued title keeps the previous list. Saved names appear in the catalogue and can be searched. Changing folders inside a mounted directory requires no rebuild.

## Private screenings

Choose **Private → New screening**, search for a movie or episode and select it. Optionally enable Quiet Light or enter an invitation address. Choose **Prepare & Play**. Up to two private sessions can coexist with the watch party. Preparation waits for the shared conversion lane. The link appears once video and audio are ready. Check email status and copy the link manually if delivery fails.

Anyone with the link can watch and seek this title. Use one viewer per link. Opening the link resumes playback, sometimes requiring a tap. Select High, Auto, 720p, 480p or audio only. Lower resolutions may take time. CC lists available subtitles. Quiet Light starts at 55% brightness and can be adjusted up to 100%. It does not remove flashes. Native fullscreen, HDR and picture-in-picture may bypass filters.

End session revokes the link. Otherwise it expires after 72 hours without playback progress, starting at readiness or completion. Reopening after completion starts a replay. Lower resolutions may need preparation again. Ending the main room leaves private screenings available.
