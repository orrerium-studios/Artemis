# Artemis's window: its structure

The 1 page that says what each region of the window is for, what JP does there and the standard it follows (issue 140; JP's words of 2026-12-10 on the layout are in `docs/DECISIONS.md`, the rows of #140). This is a draft for JP's review: no app code follows it until he approves it with its mockups, 1 per view, in `review/layout-draft/`. The window is a workbench, the structure of VS Code's workbench (code.visualstudio.com/docs/getstarted/userinterface), styled to Microsoft's Fluent 2 design system for Windows apps (fluent2.microsoft.design). A change to the structure changes this page first.

```
+--+-------------+------------------------------------------------------+
|  | SIDE BAR    | [Chat x] [#283 Lightmaps x] [Report x]   | [Beam x]  |
|A | (1 panel:   |                                          |           |
|C |  the        |   MAIN AREA: tabs in 1 or 2 groups,      |  2nd      |
|T |  activity   |   split side by side                     |  group    |
|  |  picked)    |                                          |           |
+--+-------------+------------------------------------------------------+
| STATUS BAR: Today $4.10 . 2 waiting for you . Artemis 2.5.0            |
+-------------------------------------------------------------------------+
```

## Two places for projects

JP's portfolio, his games, apps and tools (Beam, ProtoZoa, SlowLight, Starscream, MediaScraper), lives in **Portfolio**. The studio's own repositories, the machinery that runs the studio (Artemis, StudioPolicy, StudioOperations, ProjectTemplate, FrappeStack, StudioIssues, StudioSite and UserFolder), live in **Studio**, never among his projects. A project's place is the folder it sits in under Orrery: `Studio` goes to Studio, `Games`, `Apps` and `Tools` go to Portfolio; UserFolder, the repository of his user settings folder outside Orrery, is placed in Studio by name.

## Activity bar

A strip of icons at the far left, 48 px wide (VS Code, Activity Bar; Fluent System Icons, regular style at 24 px): **Chat**, **Sessions**, **Portfolio**, **Studio**, **Report** and, at its foot, **Settings**. Each has a tooltip with its name and its shortcut. A badge shows where something waits on JP: Chat and Sessions show how many questions wait for him. A click shows that activity's panel in the side bar; a click on the activity already shown hides the side bar.

## Side bar

1 panel at a time, for the activity picked (VS Code, Primary Side Bar). It resizes by dragging its edge or with the arrow keys on it, hides and shows with **Ctrl+B**, and moves to the right of the main area with **Move side bar right**. Each row is 1 line with an optional second line of 12 px text, never more (Fluent 2, List; Nielsen's heuristic 8, aesthetic and minimalist design).

- **Chat**: Artemis's chats, newest first, **New chat** at the top. The master chat, Artemis's conversation about the whole studio, is pinned first and opens by default.
- **Sessions**: every session of every project, with a filter, grouped by state (the grouped list of Linear and GitHub's pull requests): **Waiting on you**, **Running**, **Blocked**, **Finished** (folded). Each row: its state dot, its issue and title on the first line; its project and what it waits on on the second; the time of its last step at the right. A click opens it as a tab.
- **Portfolio**: **All projects** at the top, which opens the Portfolio tab; then the projects **in focus**, those with a session that is not finished or that JP pinned with **Focus**, each with its count of running sessions and of questions; every other project, the parked ones among them, folds into **Inactive**. A click on a project opens its tab.
- **Studio**: **Overview** at the top, which opens the Studio tab; then the studio's repositories, each with its count of running sessions; **Usage and cost** opens the runs and their cost.
- **Report**: the days of the morning report, newest first; a click opens that day's report.
- **Settings**: opens the Settings tab.

## Main area

Tabs in up to 2 groups side by side (VS Code, Editor Groups; WAI-ARIA, tabs). The master chat fills it by default. Opening a tab that is open moves to it. A tab closes with its x or **Ctrl+W**, drags to reorder or to the other group, and **Split right** (Ctrl+\\) moves the active tab into a group of its own beside it. Each tab keeps what JP typed in it while he is elsewhere, and nothing that updates erases it (#139).

- **A chat tab**: the questions waiting for JP pinned at its top, 1 at a time with < and >, with **Answer**, **Reply** and **Skip** (#135); the conversation, with the projects' events as quiet 1-line entries (#130) and his answers with the sessions' responses (#137); the master chat opens with a short **What changed** summary of at most 5 lines and a link to the Report (#127); the message box, whose **Send** becomes **Stop** while Artemis writes; Escape stops, and Escape again takes back the last message (#136).
- **A session tab**: its title, renamed in place by a click; under it, 1 line of chips: project, branch, pull request (its number and state, never its address) and state; a **...** menu with Rename, Archive, Open the pull request and Open the issue (Nielsen's heuristic 8, rare actions in a menu); the questions it asks pinned at its top; its messages and JP's as a conversation, each run of tool steps folded into 1 line that opens; the message box, whose **Send** becomes **Stop** while it writes.
- **The Portfolio tab** (#133): his projects only, each a card in a grid (Fluent 2, Card) with 4 lines at most: its name and type; its state as 1 word with a dot; what runs now (a count of sessions, the first one's title); and what waits on him as a count ("3 questions, 30 issues"). No issue numbers in a row, no addresses, no lists. A click on a card opens that project's tab; **Add a project** sits at the end of the grid.
- **A project tab**: its state and its next group; its sessions, chats and open pull requests as 3 short lists, each with **Show all**; its part of the morning report folded; **Focus**, **Park**, **Make active** and **Remove** in its **...** menu.
- **The Studio tab** (#128): the studio as a dashboard (Fluent 2, the dashboard pattern of tiles above tables): tiles for today's cost, the questions waiting, the sessions running and the checks failing; a table of the studio's repositories, 1 row each, with its state, its running sessions and its last release; then what waits on JP, as counts by kind.
- **Report**, **Usage and cost** and **Settings** tabs: 1 day's morning report, the runs with their cost by day, and the model and effort.

## Status bar

Along the bottom, 24 px (VS Code, Status Bar): today's cost, the count waiting for JP, which opens the Sessions panel, **Commands (Ctrl+K)** and the version.

## Command palette

**Ctrl+K** opens 1 box that reaches every activity, tab, chat, session, project and command by typing (VS Code, Command Palette): Toggle side bar, Move side bar left or right, Split right, Close tab, New chat, Reset layout. Up and Down pick, Enter runs, Escape closes.

## The layout kept

The side bar's width, side and visibility, the activity shown, the open tabs, the active tab of each group and the split are kept between launches; **Reset layout** in the palette and in Settings puts them back to the master chat alone with the Chat panel (VS Code, workbench state).

## A narrow window

Below 760 px wide the side bar lies over the main area while it is shown and hides once a row is picked; the tabs stay on 1 line and scroll; the activity bar stays (VS Code and Fluent 2, responsive layout).

## Look

Fluent 2 tokens: Segoe UI Variable on the type ramp (caption 12/16, body 14/20, subtitle 20/28, title 28/36), spacing on a 4 px grid, neutral backgrounds in layers, the brand color for the item picked and the focus ring, corner radius 4 px for controls and 8 px for cards. Light and dark follow Windows (prefers-color-scheme). Every color pair meets WCAG 2.2 AA. Everything updates itself as it happens.
