# Asking an AI agent

An AI agent can answer questions about the database in plain language, such as
*Which gerbils on the daily check have no entry this week?* It reads through a
small read-only server that comes with the database. The MATLAB app has a chat
window that uses it ([the app's README](https://github.com/dstolz/CarasLabDB-app#readme));
other AI programs can be connected too.

## What it can do

Look up subjects, sessions, events, files and their lineage, form entries, tags,
variables, the colony, the NAS search and the integrity report, and count them.

## What it cannot do

- It cannot change anything. It has no way to write, and it is connected with a
  login that may only read.
- It cannot run database commands of its own, only the questions it is given
  tools for.
- It does not see earlier states of descriptive records (an animal's details
  before an edit, a renamed id).

## Use the answers with care

- An answer is the model's account of what it read. Check values in the results
  it shows, or on the dashboard, before you use them.
- A long result is cut and says so (200 rows unless more are asked for, 1000 at
  most). Do not take a cut list for the total: ask for a count.
- What the agent reads is sent to the model it uses. Ask the administrator which
  model that is.

Setting it up, for the administrator:
[mcp-server.md §5](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/mcp-server.md#5-configure) and, for lab computers,
[A desktop agent on a workstation](https://github.com/dstolz/CarasLabDB/blob/master/design_docs/mcp-server.md#a-desktop-agent-on-a-workstation).
