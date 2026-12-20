# Rhythmbox-Track-Shuffle
A replacement for Rhythmbox's native shuffle mode, with non-repeating track randomization, persistent playback order, and independent library browsing.

## Using Track Shuffle

- Click Rhythmbox's Shuffle button to toggle shuffle without interrupting playback. When stopped, it prepares the saved shuffle (or a new shuffle) for the next Play press. Resume Shuffle explicitly returns to the saved bookmark.
- Open **View Shuffle Queue** in the Library sidebar or Tools menu to inspect the session and use **Resume Shuffle**, **Reshuffle**, **New Shuffle**, or **Suspend Shuffle**.
- Reshuffle retains the original membership; New Shuffle snapshots the current filtered selection. Replacing an unfinished session requires confirmation.
- Suspend Shuffle returns to ordinary sequential playback and selects the Music view without discarding the saved deck or interrupting the current track. The toolbar Shuffle button also suspends the shuffle without interrupting playback or changing the selected page.
- Library browsing does not change the existing shuffle sequence.
- The active track is highlighted in the queue independently of row selection.

Current stable version: `1.0.0`.
