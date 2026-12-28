# Mirror console and linked view

[Workbench controls](guide.md#workbench-controls) · [简体中文](multiview.zh.md)

Select a device in the sidebar to open its stream. The top bar shows the current device, control status and stream details. Use the toolbar below the picture to watch or take control. On a narrow screen, swipe across the status bar to see more.

## Arrange the workspace

- **Sidebar:** Drag the six-dot handle on a device or ALAS instance, or focus the handle and press ↑ or ↓. The lists are ordered separately. Drag the sidebar edge on desktop to change its width; double-click to reset it. These preferences stay in this browser for your account.
- **Console:** Administrators can open **Console** in the top bar. It lists only devices added to ScrcpyGate. Choose **Start snapshots** on one window or **Snapshot all** to start previews. Choose **Open** to return to a single device.
- **Pictures:** **Auto fit** preserves each stream's aspect ratio. Choose **Follow device** to mix portrait and landscape views. Drag the zoom slider to size windows manually, then select **Auto fit** to switch back.

## Use ALAS alongside the streams

The workbench's [profile editor](guide.md#profile-settings-and-native-webui) shows the native ALAS fields you can access. It does not load the full WebUI or use an iframe. You can edit permitted fields when the task is stopped. Only administrators can open the full site under **ALAS management → Native WebUI**.

1. With ALAS enabled, select **Linked view** beside **ALAS instances**. Select an instance to show its profile or switch profiles without restarting previews.
2. Standard users can view one device and only the profiles assigned to them for that device. For administrators, the linked pane shows only devices selected manually or already streaming. Select an online device in the sidebar to preview it. Select another to add a second preview, or select the same device again to remove it. You need not open **Console** first.
3. On desktop, streams appear on the left and the editor on the right. **Auto fit** chooses rows and columns based on the available area and each stream's aspect ratio. For example, widening the pane can change four landscape streams from one column to a 2×2 grid. Drag the divider or use the arrow keys to resize the pane; double-click to restore automatic sizing. Select **Linked view** again to close the editor.

If you are already watching a single stream, **Linked view** keeps the stream and its bottom toolbar. Adding a second device switches both to previews. Request control again in the preview windows.

## Control one or several devices

**Linked view** changes the layout. It does not synchronize input. In either multi-device view, select **Control mode**, then **Control** below each running preview you want to operate. Wait for each request to succeed. By default, input affects only the window you use. A device under someone else's control stays view-only.

Once you control at least two windows, select **Sync controls** to send input to all controlled windows. Touches and scrolling use relative positions, not matching buttons. Keyboard input and pasted text are shared too. **Turn sync off before entering sensitive text.** ALAS edits are never broadcast to the devices.

Select **Sync controls** again to work independently. Removing a window releases control of that device only. Sync turns off automatically when fewer than two controlled windows remain. Use **Exit control** to release all windows.

## On a phone

On narrow screens, **Linked view** stacks the panes. In **Console** (the four-square icon), tap the sliders for **Display settings** or the pointer for **Control mode**. Swipe inside a controlled picture to operate the device, or start a swipe on its name to scroll the workspace.
