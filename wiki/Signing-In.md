# Signing in and out

The forms page is at `/forms/` on the lab's server; the dashboard links to it
with **Enter data →**. The administrator gives you the address and your login.

## Sign in

Type your own database login and its password, the ones you use from the lab's
programs, and press **Sign in**. Everything you enter is recorded under that
login, so never enter data under somebody else's.

- *The login or password is not right.* Type both again. After several wrong
  passwords in a row the page makes you wait half a minute.
- *Sign in with your own lab login, not an administrator's.* The database's
  administrator accounts cannot enter data here.
- *is not a lab member's login.* The login exists but may not record data.
  Ask the administrator.

The page never asks you to change your password. The administrator can set a
new one ([Members and logins](Members-and-Logins#passwords)).

## When the page signs you out

A sign-in ends after 30 minutes in which the page asked the server nothing, and
12 hours after you signed in. (These are the usual settings; the administrator
can choose others.) The page then shows the sign-in with the reason.

Nothing you saved is lost. What you had typed and not saved is still on the
form when you sign in again with the same login, and entries still waiting are
sent.

One browser has one sign-in for all its tabs. When somebody signs in as another
login in another tab, this tab is signed out too: sign in again here.

When the administrator has disabled your login or taken it out of the lab's
members, the page signs you out at your next step and says so. Nothing is done
under that login from then on; entries not yet saved are kept in this browser.

## Sign out

Press **Sign out** when you leave a shared computer. If something is still
unsent, the page says so first: it stays in this browser and is sent the next
time you sign in here. Signing out also deletes the copy of subjects and forms
the page keeps for working offline.

More: [forms.md, Security](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/forms.md#8-security).
