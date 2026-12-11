# Artemis's window: its structure

The 1 page that says what each region of the window is for, what JP does there and the standard it follows (issue 140; JP's words of 2026-12-10 on the layout are in `docs/DECISIONS.md`, the rows of #140). This is a draft for JP's review: no app code follows it until he approves it with its mockups, 1 per view, in `review/layout-draft/`. A change to the structure changes this page first.

## The idea: 1 workspace at a time

The window is split into workspaces, and each owns the whole main area while it is shown, the way the app bar of Microsoft Teams works (Chat, Teams and Calendar each replace the main area; learn.microsoft.com/microsoftteams/teams-overview) and as Fluent 2's navigation guidance describes for an app's top-level destinations (fluent2.microsoft.design, Navigation). Nothing of one workspace shows inside another: no strip of tabs mixes kinds of things, a project is never a tab beside a chat, and a session is never a tab beside a project. The look is Microsoft's Fluent 2 design system for Windows apps.

```
+--+-------------+------------------------------------------------------+
|  | SIDE BAR    | MAIN AREA, owned by the workspace picked:             |
|A | (the        |   Chat:      tabs of conversations only              |
|C |  workspace's|   Sessions:  tabs of sessions only, split in 2       |
|T |  own list)  |   Portfolio: a dashboard, a project as a page        |
|  |             |   Studio:    a dashboard, a repository as a page     |
+--+-------------+------------------------------------------------------+
| STATUS BAR, the same in every workspace: cost . waiting . version      |
+-------------------------------------------------------------------------+
```

## Activity bar

A strip of icons at the far left, 48 px wide (VS Code, Activity Bar; Teams, app bar; Fluent System Icons, regular style at 24 px): **Chat** (Ctrl+1), **Sessions** (Ctrl+2), **Portfolio** (Ctrl+3), **Studio** (Ctrl+4), **Report** (Ctrl+5) and, at its foot, **Settings**. Each opens its workspace. Each has a tooltip with its name and shortcut. A badge shows how many questions wait on JP there: on Chat, those pinned in his chats; on Sessions, the sessions that ask him. Each workspace keeps its own state while JP is in another (its open tabs, its split, the page it shows, what he typed), so coming back puts him where he left it.

## The workspaces

Each workspace below says what it holds, what it never holds, and how JP gets in and out.

### Chat

- **Holds**: the master chat, Artemis's conversation about the whole studio, and his other conversations with Artemis. The side bar lists them, newest first, with **New chat** at the top and the master chat pinned first. The main area holds conversations as tabs, only conversations. A chat tab has the questions waiting for JP pinned in their own row at its top (#135), the conversation with the projects' events as quiet 1-line entries (#130), and the message box, whose **Send** becomes **Stop** while Artemis writes; Escape stops, and Escape again takes back the last message (#136). The master chat opens with a **What changed** summary of at most 5 lines and a link to the Report (#127).
- **Never holds**: a session, a project, a repository, the report.
- **In**: the Chat icon or Ctrl+1; the window opens here, on the master chat.
- **Out**: another icon. A session named in a chat is a link that opens it in Sessions; a project named in a chat is a link that opens its page in Portfolio or Studio.

### Sessions

- **Holds**: every session of every project. The side bar lists them with a filter, grouped by state (the grouped list of Linear and GitHub's pull requests): **Waiting on you**, **Running**, **Blocked**, **Finished** (folded); each row is its state dot and its issue and title, with 1 second line for its project and what it waits on, and the time of its last step. The main area holds sessions as tabs, only sessions, in up to 2 groups side by side (VS Code, Editor Groups): a tab closes with its x or Ctrl+W, drags to reorder or to the other group, and **Split right** (Ctrl+\\) moves it beside. A session tab shows its title, renamed in place by a click; under it, 1 line of chips: project, branch, pull request (its state, never its address) and state; a **...** menu with Rename, Archive, Open the pull request, Open the issue and Show the project (Nielsen's heuristic 8, rare actions in a menu); its question to JP pinned in its own row at its top; its messages and JP's, each run of tool steps folded into 1 line; and the message box, whose **Send** becomes **Stop** while it writes.
- **Never holds**: a chat with Artemis, a project page, a dashboard.
- **In**: the Sessions icon or Ctrl+2; the waiting count in the status bar; a session's link in a chat or on a project page, which opens its tab here.
- **Out**: another icon; **Show the project** in a session's menu opens its project's page in Portfolio or Studio.

### Portfolio

- **Holds**: JP's games, apps and tools (Beam, ProtoZoa, SlowLight, Starscream, MediaScraper), never the studio's repositories. The side bar lists the projects **in focus** (with a session that is not finished, or pinned with **Focus**), then **Inactive**, folded. The main area has no tabs: it shows the **dashboard**, a grid of cards (Fluent 2, Card), 4 lines each at most: name and type; state; what runs now; what waits on him, as a count. A click on a card or on a project in the side bar opens that **project's page** in the same place, with a breadcrumb at its top, **Portfolio > ProtoZoa** (Fluent 2, Breadcrumb). The page shows the project's state and its next group, then short lists of at most 5 rows with **Show all**: its sessions, its chats, its open pull requests, and its part of the morning report, folded. **Focus**, **Park**, **Make active** and **Remove** are in its **...** menu. **Add a project** ends the dashboard's grid.
- **Never holds**: a session or a chat opened inside it. A session's row on a project page is a link that opens it in Sessions, and a chat's row opens it in Chat.
- **In**: the Portfolio icon or Ctrl+3, which shows the dashboard or the page JP left; **Show the project** from a session.
- **Out**: **Portfolio** in the breadcrumb, or Alt+Left, back to the dashboard; another icon to leave.

### Studio

- **Holds**: the repositories that run the studio (Artemis, StudioPolicy, StudioOperations, ProjectTemplate, FrappeStack, StudioIssues, StudioSite and UserFolder), apart from his portfolio. The same pattern as Portfolio: the side bar lists **Overview**, **Usage and cost** and the repositories; the main area shows the **Studio overview**, a dashboard (#128) with tiles for today's cost, the questions waiting, the sessions running and blocked, a table of the repositories, 1 row each, and what waits on JP as counts by kind; a repository opens as its page with the breadcrumb **Studio > Artemis**, built as a project page is; **Usage and cost** is a page of the runs and their cost by day.
- **Never holds**: a game, app or tool of the portfolio; a session or chat opened inside it.
- **In**: the Studio icon or Ctrl+4; **Show the project** from a session of a studio repository.
- **Out**: **Studio** in the breadcrumb, or Alt+Left; another icon.

### Report and Settings

- **Report**: the side bar lists the days of the morning report, newest first; the main area shows the day picked as 1 page. It never holds anything else. In: the Report icon, Ctrl+5, or **Open the morning report** in the master chat. Out: another icon.
- **Settings**: 1 page with the model and effort of Artemis's own runs and **Reset layout**. In: the Settings icon. Out: another icon.

## A project's place

A project's place is the folder it sits in under Orrery: `Studio` goes to Studio, `Games`, `Apps` and `Tools` to Portfolio. UserFolder, the repository of JP's user settings folder outside Orrery, is placed in Studio by name.

## Side bar

1 panel, the list of the workspace shown (VS Code, Primary Side Bar). It resizes by dragging its edge or with the arrow keys on it, hides and shows with **Ctrl+B**, and moves to the right with **Move side bar right**. Each row is 1 line with at most 1 second line of 12 px text.

## Status bar

Along the bottom, 24 px, the same in every workspace (VS Code, Status Bar): today's cost, the count waiting for JP, which opens Sessions, the count of sessions running, **Commands (Ctrl+K)** and the version. Every count in the window comes from the same records, so the status bar, the badges, the Sessions groups and the dashboards always agree.

## Command palette

**Ctrl+K** opens 1 box that reaches every workspace, chat, session, project and command by typing (VS Code, Command Palette); picking a chat goes to Chat, a session to Sessions, a project to its page. Up and Down pick, Enter runs, Escape closes.

## The layout kept

The side bar's width, side and visibility, the workspace shown and each workspace's own state (its tabs, split and page) are kept between launches; **Reset layout** in the palette and in Settings puts them back to the master chat alone in Chat (VS Code, workbench state).

## A narrow window

Below 760 px wide the side bar lies over the main area while it is shown and hides once a row is picked; tabs stay on 1 line and scroll; the activity bar stays (Fluent 2, responsive layout).

## Look

Fluent 2 tokens: Segoe UI Variable on the type ramp (caption 12/16, body 14/20, subtitle 20/28, title 28/36), spacing on a 4 px grid, neutral backgrounds in layers, the brand color for the item picked and the focus ring, corner radius 4 px for controls and 8 px for cards. Light and dark follow Windows (prefers-color-scheme). Every color pair meets WCAG 2.2 AA. Everything updates itself as it happens, and nothing erases what JP is typing (#139).
