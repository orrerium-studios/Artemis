# Artemis's window: its structure

The 1 page that says what each region of the window is for, what JP does there and the standard it follows (issue 140). JP's words of 2026-12-10 on the window are the rows of #140 in `docs/DECISIONS.md`; the last section of this page checks the draft against each of them. This is a draft for JP's review: no app code follows it until he approves it with its mockups, 1 per view, in `review/layout-draft/`. A change to the structure changes this page first.

## The idea

A session is a conversation, as the master chat is, so both live in 1 place, **Conversations**, the pattern of every chat product (Teams' Chat, Slack's sidebar of channels and direct messages): 1 list on the left, 1 conversation open beside it. Everything else is a place of its own that owns the whole main area while it is shown (Teams' app bar; Fluent 2, Navigation): **Portfolio** for his games, apps and tools, **Studio** for the studio's own repositories, **Report** for the morning report, **Settings**. The master chat also docks on the right of every place as a panel that folds to a slim tab, so JP answers any question from it wherever he is. No place shows the parts of another, and no region repeats what another shows. The look is Microsoft's Fluent 2 design system for Windows apps.

```
+------+--------------------+----------------------------------+---------+
| Conv.| Master chat        | 1 conversation: the master chat  | MASTER  |
| Port.| ProtoZoa       v   | or a session, the same view for  | CHAT    |
| Stud.|   o #211 ...       | both; 2 side by side when split  | panel:  |
| Rep. |   ! #198 ...       |                                  | every   |
|      | Studio         v   |                                  | question|
| Set. | Inactive       >   | [message box]           [Send]   | (folds  |
|      |                    |                                  | to tab) |
+------+--------------------+----------------------------------+---------+
| Today $4.10 . Live, updated 03:41 . Commands (Ctrl+K) . Artemis 2.5.0    |
+---------------------------------------------------------------------------+
```

## App bar

A strip at the far left, 64 px wide, each place an icon with its name under it (Teams, app bar; Fluent System Icons, regular style at 24 px): **Conversations** (Ctrl+1), **Portfolio** (Ctrl+2), **Studio** (Ctrl+3), **Report** (Ctrl+4) and, at its foot, **Settings**. The place shown is marked by a bar of the brand color. It has no badges: a question to JP shows only in the conversation that asks it. Each place keeps its own state while JP is in another (the conversation open, the split, the page shown, what he typed), so coming back puts him where he left it.

## Conversations

- **The list** (Slack, sidebar; Fluent 2, Tree): **Master chat**, Artemis's conversation about the whole studio, as the fixed first row, always there, in a slightly different shade and with no icon; under it JP's other chats with Artemis, folded, with **New chat**. Then each project **in focus** (an active one, one with a session that is not finished, or one pinned with **Focus**) as a group that folds and unfolds with 1 click, any number open at once and remembered; a folded group shows its counts on its own line ("2 running, 1 blocked"). The studio's repositories form 1 group of their own, **Studio**, apart from his projects. Every parked project folds into **Inactive**. A session's row is its state mark (running, asking, blocked, finished), its issue and title, and 1 second line of what it last did, with the time; no branch, no "waiting for you" section, no notice. A group shows its running and asking sessions; its **Blocked** and **Finished** sessions fold at its end, each with its count. A **Filter** box at the top narrows the list. The list updates itself as sessions start, step and end, and never moves a row JP is pointing at.
- **The conversation view**, the same for the master chat and a session: its title, renamed in place by a click; for a session, 1 line under it with its project, its pull request's state and its state; a **...** menu with Rename, Archive, Open the pull request, Open the issue and Show the project (Nielsen's heuristic 8, rare actions in a menu; the same menu on a right-click in the list). The questions it asks JP pinned in their own row at its top, 1 at a time with < and >, with **Answer**, **Reply** and **Skip** (#135); the master chat pins every question waiting, a session pins its own. Then the conversation: JP's messages and the answers, the projects' events as quiet 1-line entries in the master chat (#130), JP's answers with the sessions' responses (#137), each run of tool steps folded into 1 line that opens. The master chat opens with a **What changed** summary of at most 5 lines and a link to the Report (#127). The message box at the foot, whose **Send** becomes **Stop** only while an answer is being written; Escape stops, and Escape again takes back the last message (#136).
- **Split**: **Open to the side** in a row's menu, or Ctrl+click, opens a 2nd conversation beside the 1st (VS Code, Editor Groups); each half has its own x. A split holds conversations only.
- **Never holds**: a dashboard, a project page, the report.
- **In and out**: the app bar or Ctrl+1; the window opens here, on the master chat. **Show the project** in a session's menu goes to that project's page in Portfolio or Studio; a project or session named in a conversation is a link to its place.

## The master chat panel

The master chat docks on the right side of the window in every place, Conversations, Portfolio, Studio and Report, so JP answers questions from it without going to each session (Teams' and Outlook's Copilot pane; VS Code, Secondary Side Bar). Collapsed, it is a slim tab on the right edge, **Master chat**, with the count of questions waiting in it; a click or **Ctrl+Alt+B** opens it. Open, it is the master chat itself: every waiting question pinned at its top, 1 at a time with < and >, with **Answer**, **Reply** and **Skip**; the conversation; and the message box. Its head has **Open in Conversations** and **Collapse**. Each session still pins its own question, so JP answers in the session or in the panel, as he chooses, and an answer given in 1 place clears the question in both. The panel does not show while the master chat is the conversation open in Conversations, so it never repeats it. It resizes by dragging its edge, and its width and whether it is open are kept.

## Portfolio

- **Holds**: JP's games, apps and tools (Beam, ProtoZoa, SlowLight, Starscream, MediaScraper), never the studio's repositories. It has no list beside it: the main area is the **dashboard**, a grid of cards (Fluent 2, Card), 4 lines each at most: name and type; state; what is in progress; what waits on his decision, as a count. **In focus** first, **Inactive** dimmed below, **Add a project** at the end. A click on a card opens that **project's page** in the same place, with a breadcrumb at its top, **Portfolio > ProtoZoa**, and a back arrow (Fluent 2, Breadcrumb). The page shows what only it shows: its state and the group in progress, its next group, the issues waiting for his decision as a count with a link to them on GitHub, its open pull requests, its releases, and its part of the morning report folded; its sessions are 1 line, "3 sessions", that opens Conversations with its group unfolded. **Focus**, **Park**, **Make active** and **Remove** are in its **...** menu.
- **Never holds**: a conversation, a session's steps, a studio repository.
- **In and out**: the app bar or Ctrl+2, which shows the dashboard or the page JP left; **Show the project** from a session. **Portfolio** in the breadcrumb, the back arrow or Alt+Left goes back to the dashboard.

## Studio

- **Holds**: the repositories that run the studio (Artemis, StudioPolicy, StudioOperations, ProjectTemplate, FrappeStack, StudioIssues, StudioSite and UserFolder), apart from his portfolio, with no list beside it. 2 pages chosen at its top (Fluent 2, TabList): **Overview**, tiles (repositories active, sessions running in the studio, checks failing, open pull requests) above a table of the repositories, 1 row each, with its state, its sessions, its last merge and its last release, and **Lately**, the studio's last events; and **Usage and cost**, the runs with their cost by day (#128). A repository opens as its page with the breadcrumb **Studio > Artemis**, built as a project page is.
- **Never holds**: a game, app or tool of his portfolio; a conversation.
- **In and out**: the app bar or Ctrl+3; **Show the project** from a studio session. The breadcrumb, the back arrow or Alt+Left goes back.

## Report

- **Holds**: the days of the morning report as a short list, newest first, beside the day picked as 1 page: each project a section that opens with its summary line (merged, blocked, next), its details folded.
- **Never holds**: anything that is not the report.
- **In and out**: the app bar or Ctrl+4, or **Open the morning report** in the master chat.

## Settings

1 page: the model and effort of Artemis's own runs, the side the list sits on, and **Reset layout**. In and out: the app bar.

## A project's place

A project's place is the folder it sits in under Orrery: `Studio` goes to Studio, `Games`, `Apps` and `Tools` to Portfolio. UserFolder, the repository of JP's user settings folder outside Orrery, is placed in Studio by name.

## Made to be arranged

The list of Conversations and of Report resizes by dragging its edge or with the arrow keys on it, hides and shows with **Ctrl+B**, and moves to the right in Settings (VS Code, Primary Side Bar). The master chat panel resizes the same way and collapses to its tab with **Ctrl+Alt+B**. In the list, project groups reorder by dragging, and **Pin to top** in a session's menu keeps it first in its group. **Customize cards** in the Portfolio's **...** menu picks which 4 facts each card shows. **Ctrl+K** opens 1 box that reaches every place, conversation, project and command by typing (VS Code, Command Palette). The list's width, side and visibility, the panel's width and whether it is open, the place shown, each place's state, the split, the folded groups, their order, the pinned sessions and the card facts are kept between launches; **Reset layout** puts them back to the master chat alone (VS Code, workbench state). Below 760 px wide the list lies over the conversation while it is shown and hides once a row is picked.

## Status bar

Along the bottom, 24 px, the same in every place (VS Code, Status Bar): today's cost, **Live** with the time of the last update, the time GitHub was last read for Portfolio and Studio, **Commands (Ctrl+K)** and the version. It repeats no count that a place shows.

## Where the facts come from

No view waits on GitHub (JP's words on local copies, `docs/DECISIONS.md:51`; stale-while-revalidate, RFC 5861). The conversations, the sessions and their steps come from Artemis's own store, the ledger and each session's record. What git holds, a project's last merge, is read from JP's local checkout under Orrery. What lives only on GitHub (issues, pull requests, the last run of the checks, releases, the issues waiting for his decision) comes from a snapshot the service reads again in the background on its poll once it is 10 minutes old; a view that finds it older asks for a new read and shows what it has at once. The status bar says when it was read. Portfolio and Studio open in under 1 second.

## Look

Fluent 2 tokens: Segoe UI Variable on the type ramp (caption 12/16, body 14/20, subtitle 20/28, title 28/36), spacing on a 4 px grid, neutral backgrounds in layers, the brand color for the item picked and the focus ring, corner radius 4 px for controls and 8 px for cards. Light and dark follow Windows (prefers-color-scheme). Every color pair meets WCAG 2.2 AA. Everything updates itself as it happens, and nothing erases what JP is typing (#139).

## JP's statements and where the draft meets them

Each statement JP made on the window on 2026-12-10, by its row in `docs/DECISIONS.md`, and where this draft meets it; the mockups named are in `review/layout-draft/`.

| JP's statement | Where the draft meets it |
|---|---|
| `DECISIONS.md:40`, the list folds | Each project in the Conversations list folds and unfolds with 1 click, any number open at once, remembered (1, 2). |
| `DECISIONS.md:40`, updates itself | The list, the conversation and the dashboards update as things happen; the status bar shows **Live** and the time of the last update (every view). |
| `DECISIONS.md:40`, all pieces work together | 1 record behind every count; a session links to its project's page, a project to its sessions, and the master chat to the Report (1, 5). |
| `DECISIONS.md:40`, no "waiting for you" in the list | No waiting section, notice or badge in the list, the app bar or the status bar; a question is pinned only in the master chat, its panel, and the session that asks, and the panel's slim tab counts the questions in it (1, 2, 4, 9). |
| `DECISIONS.md:40`, the left covers sessions and projects only | The list holds the master chat, then sessions grouped by project; nothing else (1, 2, 3). |
| `DECISIONS.md:41`, no standing Stop, Archive or Rename | Stop shows only in place of Send while an answer is written; Rename is a click on the title; Archive is in the **...** menu (1, 2, 3). |
| `DECISIONS.md:43`, the left column has a purpose | Each row shows what the session last did and its state, not titles and branches (1, 2). |
| `DECISIONS.md:43`, only projects in focus, the rest under Inactive | In focus open, every other project folded into **Inactive** in the list and dimmed on the dashboard (1, 4). |
| `DECISIONS.md:43`, a way to navigate sessions and the master chat | Conversations, the first place of the app bar, opens on the master chat with every session beside it (1). |
| `DECISIONS.md:44`, professional and streamlined | 5 places, 1 list and 1 view each, Fluent 2 throughout, rare actions in menus (every view). |
| `DECISIONS.md:44`, modular and customizable | The list and the master chat panel resize, hide and keep their widths; the list moves sides; project groups reorder; sessions pin to the top of their group; Portfolio cards show the facts JP picks; 2 conversations split; layout kept and reset (3, 9, and **Made to be arranged**). |
| `DECISIONS.md:44`, easily navigable, everything in sensible places | Named app bar icons, Ctrl+1 to Ctrl+4, Ctrl+K, breadcrumbs and Alt+Left (every view). |
| `DECISIONS.md:46`, studio files apart from his portfolio | Studio is its own place, and its sessions are their own group in the list (1, 7). |
| `DECISIONS.md:47`, real separation, no portfolio as a session tab | Portfolio, Studio and Report each own the main area; a project opens as a page, never beside a conversation (4, 5, 7, 8). |
| `DECISIONS.md:48`, chat and sessions are 1 thing | 1 place and 1 view for the master chat and every session (1, 2, 3). |
| `DECISIONS.md:49`, the master chat's row a slightly different shade, locked there, no pin | The fixed first row of the list, shaded, with no icon (1, 2, 3, 9). |
| `DECISIONS.md:49`, a collapsible master chat on the right, reached from each session | The master chat panel on the right in every place, collapsed to a slim tab or open (2, 3, 4, 5, 7, 8 collapsed; 9 open). |
| `DECISIONS.md:49`, answer from the master or in each session | The panel pins every waiting question; each session pins its own; an answer in either clears both (2, 9). |
| No 2 views alike, no region repeated | Conversations is a list and a conversation, with the master chat panel beside a session, never beside the master chat; Portfolio cards; a project page of facts no other view shows; Studio tiles and a table; Report a document. The status bar repeats no count, and no place lists what its main area already shows. |
