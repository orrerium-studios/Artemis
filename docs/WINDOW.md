# Artemis's window: its structure

The 1 page that says what each region of the window is for, what JP does there and the standard it follows (issue 140; JP's words of 2026-12-10 on the layout are in `docs/DECISIONS.md`, the rows of #140). The window is a workbench, the structure of VS Code's workbench (code.visualstudio.com/docs/getstarted/userinterface), styled to Microsoft's Fluent 2 design system for Windows apps (fluent2.microsoft.design). The code follows this page; a change to the structure changes this page first.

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

## Activity bar

A thin strip of icons at the far left (VS Code, Activity Bar; Fluent 2 icons, regular style at 24 px): **Chat**, **Sessions**, **Projects**, **Company**, **Report**, **Activity** and, at its foot, **Settings**. Each has a tooltip with its name and its shortcut, and a badge where something waits: Sessions shows how many sessions wait on JP. A click shows that activity's panel in the side bar; a click on the activity already shown hides the side bar.

## Side bar

1 panel at a time, for the activity picked (VS Code, Primary Side Bar). It resizes by dragging its edge or with the arrow keys on it, hides and shows with **Ctrl+B**, and moves to the right of the main area with **Move side bar right**.

- **Chat**: Artemis's chats, newest first, **+ New chat** at the top. The master chat, Artemis's conversation about the whole studio, is first and opens by default.
- **Sessions**: every session across all projects, with a filter, grouped by state: **Waiting on you**, **Running**, **Blocked**, **Finished** (folded). Each row: its state mark, its project, its issue and title, what it waits on and the time of its last step (the grouped list of Linear and GitHub). A click opens it as a tab.
- **Projects**: the projects **in focus**, those with a session that is not finished or that JP pinned with **Focus**, each with its chats and sessions; every other project, the parked ones among them, folds into **Inactive**. A click on a project opens its tab.
- **Company**, **Report**, **Activity**, **Settings**: a short panel that opens its tab.

## Main area

Tabs in up to 2 groups side by side (VS Code, Editor Groups; WAI-ARIA, tabs). The master chat fills it by default. Sessions, chats, projects, the company overview, the report, the activity and the settings each open as a tab; opening one that is open moves to it. A tab closes with its x or **Ctrl+W**, drags to reorder or to the other group, and **Split right** (Ctrl+\\) moves the active tab into a group of its own beside it. Each tab keeps what JP typed in it while he is elsewhere.

- **A chat tab**: the questions waiting for JP pinned at its top, 1 at a time with < and >, with **Answer**, **Reply** and **Skip** (#135); the conversation, with the projects' events (#130) and his answers to questions with the sessions' responses (#137); the master chat opens with a short **What changed** summary and a link to the Report (#127); the message box, whose **Send** becomes **Stop** while Artemis writes, and Escape stops and Escape again takes back the last message (#136).
- **A session tab**: its title, renamed in place by a click, with its project, branch, pull request and state, and a **...** menu with Rename, Archive, Open the pull request and Open the issue (Nielsen's heuristic 8, rare actions in a menu); the questions it asks pinned at its top; its messages and JP's, its tool steps folded into 1 line; the message box, whose **Send** becomes **Stop** while it writes.
- **A project tab**: its state, its chats and sessions, its open issues, its part of the morning report, and Focus, Park, Make active and Remove.
- **Company**, **Report**, **Activity** and **Settings** tabs: the studio overview as a dashboard (#128), the whole morning report, the runs and their cost, and the model and effort.

## Status bar

Along the bottom (VS Code, Status Bar): today's cost, the count waiting for JP, which opens the Sessions panel, and the version.

## Command palette

**Ctrl+K** opens 1 box that reaches every activity, tab, chat, session, project and command by typing (VS Code, Command Palette): Toggle side bar, Move side bar left or right, Split right, Close tab, New chat, Reset layout. Up and Down pick, Enter runs, Escape closes.

## The layout kept

The side bar's width, side and visibility, the activity shown, the open tabs, the active tab of each group and the split are kept between launches; **Reset layout** in the palette puts them back to the master chat alone with the Chat panel (VS Code, workbench state).

## Look

Fluent 2 tokens: Segoe UI Variable on the type ramp (caption 12/16, body 14/20, subtitle 20/28), spacing on a 4 px grid, neutral backgrounds in layers, the brand color for the item picked and the focus ring, corner radius 4 px for controls and 8 px for cards. Light and dark follow Windows (prefers-color-scheme). Every color pair meets WCAG 2.2 AA. Everything updates itself as it happens, and nothing erases what JP is typing (#139).
