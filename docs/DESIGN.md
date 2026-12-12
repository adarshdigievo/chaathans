# Chaathans desktop

The desktop icon shows a teal imp. Use a single color for the mark at small sizes. On first launch, show how to connect an agent and open a project. Show chats, test results and usage figures only when the workspace has that data.

The left sidebar holds New chat, Search, pending actions, project chats, standalone chats and Settings. Start with recent activity. Users can group projects by role and chats by who started them or when they were active. The project name opens its workspace. A plus beside it starts a project chat. Keep decisions beside the request. Open long patches, plans, recorded terminal output and previews in the right inspector. At narrow widths it opens as a sheet.

Use the same semantic theme tokens for the desktop and its local browser client. Start in System mode and follow live operating-system changes. Offer light, dark and a reversible custom palette as explicit overrides. The composer and keyboard focus must remain usable in every mode. Use Lucide for interface icons and the provider’s mark for a built-in coding client.

The Files and Changes project tabs use the main workspace. The top-right Diff button opens the project’s changed files beside the chat. The adjacent menu and the plus in the inspector switch between Files, Diff, Terminal, Activity, and Browser. Terminal opens on the agent’s recorded commands. The desktop project shell starts on request. Opening a proposal temporarily covers the workspace surface. Closing the proposal returns to it.

## Components and themes

The native workspace uses light neutral surfaces or a black canvas with a charcoal sidebar. Blue marks primary actions, links and focus. Amber marks a decision waiting on the user. Paused watches use a neutral icon and label. The token definitions live in `ui/src/design.css`. System mode follows the OS. A custom palette has a light or dark base and named colors. Preview it in chat, apply it, or restore the previous appearance in Settings. Pick legible text and controls against the selected background.

Use a 40 px title bar, a 256 px desktop sidebar, and a reading column up to 760 px wide. The composer stays within reach. The default sizes are 13 px for the interface, 14 px for chat, and 12 px for code. Users can change each font and size in Appearance. Geist Mono ships with the app. Use 16 px Lucide icons. A narrow window puts the sidebar in a drawer.

Name the outcome of a recorded check beside its evidence. Use a check or failure icon when the evidence supports it. Use a neutral fill and heavier text for the current sidebar item. Keep card and message edges free of decorative stripes. Keep approval beside the exact action. Keyboard shortcuts move between views and submit messages. Approvals require a deliberate choice. Enter steers the active run when the agent accepts steering. Cmd/Ctrl+Enter queues the next turn. When Queue is the only available action, Enter queues it.

Use a 32 px desktop height for buttons and single-line fields. Compact project actions have a 28 px target. On touch screens, allow 44 px for actions and use 16 px text in the composer. Give editable fields a stronger outline than panel dividers. Use a leading chevron for expandable details and restore keyboard focus to the opener when a dialog closes.

Kanban lives in the global sidebar by default. Its Needs you lane comes first and uses the same pending decisions as the sidebar. Other lanes show active work and chat results across projects. Ask for a board in one project to limit its scope.

Give board cards 8 px of vertical padding and 12 px on each side. Stack lanes when the board pane is under 630 px wide.

Group watches by project. Put the latest outcome beside its result link. Use rows with shared alignment and fine dividers for watches, saved rules and extensions. In the approval inbox, put the proposed action first and keep its decision buttons visible while review details are collapsed.

## Review components

Run `npm ci --prefix ui` and `npm run storybook --prefix ui` to try the components with sample data. Run `npm run build:storybook --prefix ui` to build the catalog in `ui/storybook-static/` and check the list of examples.
