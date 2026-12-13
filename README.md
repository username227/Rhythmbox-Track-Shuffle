# Rhythmbox-Track-Shuffle
A replacement for Rhythmbox's native shuffle mode, with non-repeating track randomization, persistent playback order, and independent library browsing.

## Using Track Shuffle

- Click Rhythmbox's Shuffle button to resume the saved shuffle directly. With no saved session, it starts a new shuffle from the selected Music or regular playlist.
- Open **View Shuffle Queue** in the Library sidebar or Tools menu to inspect the session and use **Resume Shuffle**, **Reshuffle**, **New Shuffle**, or **Suspend Shuffle**.
- Reshuffle retains the original membership; New Shuffle snapshots the current filtered selection. Replacing an unfinished session requires confirmation.
- Suspend Shuffle returns to ordinary sequential playback and selects the Music view without discarding the saved deck or interrupting the current track. Clicking Shuffle while already playing the saved session leaves playback uninterrupted.
- Library browsing does not change the existing shuffle sequence.
- The active track is highlighted in the queue independently of row selection.

Current stable version: `1.0.0`.
