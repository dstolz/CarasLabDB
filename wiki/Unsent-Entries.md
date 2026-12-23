# Unsent entries and working offline

Every entry is kept in your browser until the server confirms that it is in the
database. The number on the **Unsent** tab is how many are waiting. Zero is
normal.

## What the states mean

| State | Meaning | What to do |
|---|---|---|
| *waiting* | Not sent yet: the server did not answer, or the entry's author is not signed in | Nothing, or press **Send now**. It is sent by itself |
| *set aside* | The server answered with an error of its own for this item, shown beside it. Nothing was stored | Nothing: it is tried again later and by **Send now**, and the items after it are sent meanwhile. Tell the administrator if it stays |
| *refused* | The database did not accept it, and says why. Nothing was stored | See [Refused entries](#refused-entries) |
| *imported* | It came from a file and has not been checked | **Check and send…** |

Entries of another login wait until that person signs in on this browser. A
correction or a note of an entry that was set aside waits behind it.

**The entries are in this browser on this computer only.** Do not clear the
browser's site data while something is waiting, and do not enter data in a
private window. If an entry waits for long, press **Download (JSON)** to have a
copy. **Download (CSV)** is a copy to read; it cannot be imported again.

## When the server cannot be reached

The **Help** links open this wiki on the internet (or the copy the server was
set to point at), so they need that connection even while entries are kept.

The header says *Server unreachable* and a banner starting *Offline:* says what
you can still do.

- You can go on filling in forms of animals you opened in this browser before,
  as the login that was signed in, until the time the banner gives. After that
  the page takes nothing new until you can sign in again.
- What you save is kept and sent when the server answers.
- Signing in, the list of entries (so correcting and withdrawing), the plot, the
  baseline weight, adding a form to an animal, the Templates tab and the Colony
  tab need the server.

You can open the page at its usual address while the server is down, once it
has been opened in that browser before.

## Refused entries

A refused entry is never sent again by itself, and never deleted by the page.

- Its form is still open: correct it there and save again. It takes the refused
  one's place.
- Its form is gone: the row shows what was typed. Enter it again, then discard
  the refused one.
- **See what changed and decide…** or **See both notes and decide…**: somebody
  changed the same entry. See
  [When somebody changed it too](Correcting-and-Withdrawing#when-somebody-changed-it-too).

## An entry made on another version

Somebody moved the animal's form to another version of the template after you
opened it. Your entry is not stored, and you choose. The same two buttons are on
the form, if it is still open, and in the row on the **Unsent** tab:

- **Continue on version 2…** opens the form of the version in use, filled in with
  what it still has. What has no place there is listed; **Add them to the note**
  keeps it. Check the form, fill in what is new, and save. The refused entry
  leaves the list only then.
- **Save as version 1** stores the entry as you filled it in, on the version you
  filled it in on.

Choose the first when the new form asks for something you know, the second when
the session was recorded by the old form. Both need the server; while it cannot
be reached, the entry waits. An imported entry has the same choice under
**Check and send…**.

## Discard an unsent item

**Discard** removes an item that has not reached the database. Download a copy
first if you may need it. If the item was sent in that moment, the page says
that it is recorded; withdraw it from the entry list if it should not stand.

## Import a downloaded file

**Import (JSON)…** (`Ctrl+O`) reads a file made by **Download (JSON)**, in this
browser or another: a way to move unsent entries off a computer that cannot
reach the server. Imported entries are held. Their author signs in, presses
**Check and send…**, compares each one with what the database says about its
form, and sends them. One that does not match stays held.

More: [forms.md §7](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#7-when-the-server-cannot-be-reached).
