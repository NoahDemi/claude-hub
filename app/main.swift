// Claude Hub: the Mac app. A window onto the hub that runs in the background
// (hub.py, started at login), a menu bar icon, and "Claude finished" alerts.
// Build with app/build.sh.
import Cocoa
@preconcurrency import WebKit
import UserNotifications

let hubURL = URL(string: "http://127.0.0.1:8777/")!
let agentLabel = "com.claudehub.server"
let logURL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/ClaudeHub.log")

func note(_ text: String) {
    let line = "\(ISO8601DateFormatter().string(from: Date())) \(text)\n"
    if let handle = try? FileHandle(forWritingTo: logURL) {
        handle.seekToEndOfFile()
        handle.write(line.data(using: .utf8)!)
        try? handle.close()
    } else {
        try? line.write(to: logURL, atomically: true, encoding: .utf8)
    }
}

struct Conversation {
    let id: String
    let title: String
    let status: String?     // nil when it is not open in a terminal
    let tty: String?
    let since: Double       // when the status last changed, seconds
    let hidden: Bool
    let lastReply: String
}

/// A small banner in the top-right corner, drawn by the app itself. Used when
/// macOS does not let the app post system notifications.
final class Banner: NSView {
    static var showing: [NSPanel] = []
    var onClick: (() -> Void)?

    static func show(title: String, subtitle: String, body: String, onClick: @escaping () -> Void) {
        guard let screen = NSScreen.main else { return }
        let width: CGFloat = 372, height: CGFloat = body.isEmpty ? 68 : 92
        let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: width, height: height),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.level = .statusBar
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]

        let glass = NSVisualEffectView(frame: NSRect(x: 0, y: 0, width: width, height: height))
        glass.material = .popover
        glass.state = .active
        glass.blendingMode = .behindWindow
        glass.wantsLayer = true
        glass.layer?.cornerRadius = 16
        glass.layer?.masksToBounds = true

        let icon = NSImageView(frame: NSRect(x: 14, y: height - 52, width: 38, height: 38))
        icon.image = NSApp.applicationIconImage
        glass.addSubview(icon)

        func label(_ text: String, _ font: NSFont, _ color: NSColor, y: CGFloat, lines: Int) {
            let field = NSTextField(labelWithString: text)
            field.font = font
            field.textColor = color
            field.lineBreakMode = lines == 1 ? .byTruncatingTail : .byWordWrapping
            field.maximumNumberOfLines = lines
            field.cell?.truncatesLastVisibleLine = true
            field.frame = NSRect(x: 62, y: y, width: width - 76, height: CGFloat(lines) * 17)
            glass.addSubview(field)
        }
        label(title, .systemFont(ofSize: 13, weight: .semibold), .labelColor, y: height - 30, lines: 1)
        label(subtitle, .systemFont(ofSize: 12.5), .labelColor, y: height - 48, lines: 1)
        if !body.isEmpty {
            label(body, .systemFont(ofSize: 12), .secondaryLabelColor, y: 8, lines: 2)
        }

        let banner = Banner(frame: glass.frame)
        banner.onClick = onClick
        banner.addSubview(glass)
        panel.contentView = banner

        let area = screen.visibleFrame
        let taken = showing.reduce(CGFloat(0)) { $0 + $1.frame.height + 10 }
        panel.setFrameOrigin(NSPoint(x: area.maxX - width - 16, y: area.maxY - height - 12 - taken))
        panel.alphaValue = 0
        panel.orderFrontRegardless()
        NSAnimationContext.runAnimationGroup { $0.duration = 0.2; panel.animator().alphaValue = 1 }
        showing.append(panel)
        NSSound(named: "Glass")?.play()
        DispatchQueue.main.asyncAfter(deadline: .now() + 12) { dismiss(panel) }
    }

    static func dismiss(_ panel: NSPanel) {
        guard showing.contains(panel) else { return }
        showing.removeAll { $0 == panel }
        NSAnimationContext.runAnimationGroup({ $0.duration = 0.25; panel.animator().alphaValue = 0 },
                                             completionHandler: { panel.orderOut(nil) })
    }

    override func mouseDown(with event: NSEvent) {
        onClick?()
        if let panel = window as? NSPanel { Banner.dismiss(panel) }
    }

    override func hitTest(_ point: NSPoint) -> NSView? { self }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, NSMenuDelegate,
                         WKNavigationDelegate, WKScriptMessageHandler, UNUserNotificationCenterDelegate {
    var window: NSWindow?
    var web: WKWebView?
    var failures = 0

    var statusItem: NSStatusItem?
    var conversations: [Conversation] = []
    var startFolder = NSHomeDirectory()
    var menuBarWanted = true
    var busySince: [String: Date] = [:]
    var seenFirstState = false
    var systemAlerts = false   // true once macOS lets the app post notifications
    var timer: Timer?

    var notifyOn: Bool {
        get { UserDefaults.standard.object(forKey: "notify") as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: "notify") }
    }

    // MARK: start-up

    func applicationDidFinishLaunching(_ note_: Notification) {
        buildMainMenu()
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.requestAuthorization(options: [.alert, .sound]) { granted, error in
            note("system notifications allowed: \(granted) \(error.map { String(describing: $0) } ?? "")")
            DispatchQueue.main.async { self.systemAlerts = granted }
        }
        if CommandLine.arguments.contains("--test-alert") {
            // Sends one sample alert and quits; used to check alerts are allowed.
            NSApp.setActivationPolicy(.accessory)
            let sample = Conversation(id: "test", title: "Claude Hub test", status: "idle", tty: nil, since: 0,
                                      hidden: false, lastReply: "This is what an alert looks like when Claude finishes.")
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.post(sample, worked: 95, blocked: false) }
            DispatchQueue.main.asyncAfter(deadline: .now() + 9) { NSApp.terminate(nil) }
            return
        }
        if CommandLine.arguments.contains("--background") {
            NSApp.setActivationPolicy(.accessory)
        } else {
            showWindow()
        }
        timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.poll() }
        poll()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { !menuBarWanted }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showWindow()
        return false
    }

    // MARK: window

    @objc func showWindow() {
        NSApp.setActivationPolicy(.regular)
        if window == nil { makeWindow() }
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func makeWindow() {
        let config = WKWebViewConfiguration()
        config.userContentController.add(self, name: "hub")
        let web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.setValue(false, forKey: "drawsBackground")
        web.allowsMagnification = true
        self.web = web

        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 940, height: 860),
                              styleMask: [.titled, .closable, .miniaturizable, .resizable],
                              backing: .buffered, defer: false)
        window.title = "Claude Hub"
        window.titlebarAppearsTransparent = true
        window.backgroundColor = NSColor(name: nil) { appearance in
            let dark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            return dark ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 1)
                        : NSColor(srgbRed: 0.969, green: 0.961, blue: 0.937, alpha: 1)
        }
        window.minSize = NSSize(width: 460, height: 420)
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.contentView = web
        window.center()
        window.setFrameAutosaveName("ClaudeHubMain")
        self.window = window
        loadPage()
    }

    func windowWillClose(_ notification: Notification) {
        // Stay in the menu bar without a Dock icon once the window is gone.
        if menuBarWanted {
            DispatchQueue.main.async { NSApp.setActivationPolicy(.accessory) }
        }
    }

    func loadPage() {
        web?.load(URLRequest(url: hubURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 5))
    }

    @objc func reload(_ sender: Any?) {
        failures = 0
        loadPage()
    }

    func wakeHelper() {
        let wake = Process()
        wake.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        wake.arguments = ["kickstart", "gui/\(getuid())/\(agentLabel)"]
        try? wake.run()
    }

    // The background hub is not answering: wake it and try again a few times.
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        failures += 1
        if failures == 1 { wakeHelper() }
        if failures <= 10 {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.loadPage() }
        } else {
            let html = """
            <body style="font:15px -apple-system;color:#888;display:grid;place-items:center;height:90vh;text-align:center">
            <div><h2 style="color:#c15f3c">Claude Hub is not running</h2>
            <p>The background helper did not answer.<br>Press Command-R to try again.</p></div></body>
            """
            webView.loadHTMLString(html, baseURL: nil)
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if webView.url?.host == hubURL.host { failures = 0 }
    }

    // Anything that is not the hub itself opens in the normal browser.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = action.request.url, let scheme = url.scheme, scheme.hasPrefix("http"),
           url.host != hubURL.host || url.port != hubURL.port {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    // The page asks for a folder picker when starting a new conversation.
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], body["action"] as? String == "chooseFolder",
              let window = window else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.prompt = "Start Here"
        panel.message = "Choose the folder to start a new Claude Code conversation in."
        panel.beginSheetModal(for: window) { [weak self] answer in
            guard answer == .OK, let path = panel.url?.path,
                  let data = try? JSONEncoder().encode(path), let json = String(data: data, encoding: .utf8) else { return }
            self?.web?.evaluateJavaScript("window.hubFolderChosen(\(json))", completionHandler: nil)
        }
    }

    // MARK: talking to the hub

    func request(_ path: String, body: [String: Any]? = nil, done: (([String: Any]?) -> Void)? = nil) {
        var req = URLRequest(url: hubURL.appendingPathComponent(path), timeoutInterval: 30)
        if let body = body {
            req.httpMethod = "POST"
            req.setValue("1", forHTTPHeaderField: "X-Claude-Hub")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let json = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
            DispatchQueue.main.async { done?(json) }
        }.resume()
    }

    func poll() {
        request("api/state") { [weak self] json in
            guard let self = self, let json = json, let rows = json["sessions"] as? [[String: Any]] else { return }
            let settings = json["settings"] as? [String: Any]
            self.menuBarWanted = settings?["menu_bar"] as? Bool ?? true
            if let folders = json["folders"] as? [[String: Any]], let first = folders.first?["path"] as? String {
                self.startFolder = first
            }
            self.conversations = rows.map { row in
                let live = row["live"] as? [String: Any]
                return Conversation(id: row["id"] as? String ?? "",
                                    title: row["title"] as? String ?? "Untitled conversation",
                                    status: live?["status"] as? String,
                                    tty: live?["tty"] as? String,
                                    since: ((live?["since"] as? Double) ?? 0) / 1000,
                                    hidden: row["hidden"] as? Bool ?? false,
                                    lastReply: row["last_reply"] as? String ?? "")
            }
            self.watchForFinished()
            self.refreshStatusItem()
        }
    }

    // MARK: "Claude finished" alerts

    func watchForFinished() {
        let now = Date()
        var stillBusy: [String: Date] = [:]
        for conv in conversations {
            guard let status = conv.status else { continue }
            if status == "busy" {
                let start = busySince[conv.id] ?? (conv.since > 0 ? Date(timeIntervalSince1970: conv.since) : now)
                stillBusy[conv.id] = min(start, now)
            } else if let start = busySince[conv.id], seenFirstState {
                let worked = now.timeIntervalSince(start)
                if notifyOn && worked >= 15 {
                    announce(conv, worked: worked, blocked: status == "blocked")
                }
            }
        }
        busySince = stillBusy
        seenFirstState = true
    }

    func announce(_ conv: Conversation, worked: TimeInterval, blocked: Bool) {
        let send = { [weak self] in self?.post(conv, worked: worked, blocked: blocked) }
        // No alert when its own Terminal window is the one being looked at.
        if NSWorkspace.shared.frontmostApplication?.bundleIdentifier == "com.apple.Terminal", let tty = conv.tty {
            request("api/front") { json in
                if (json?["tty"] as? String) != tty { send() }
            }
        } else {
            send()
        }
    }

    func post(_ conv: Conversation, worked: TimeInterval, blocked: Bool) {
        let content = UNMutableNotificationContent()
        content.title = conv.title
        let minutes = Int(worked / 60)
        let took = minutes >= 1 ? "after \(minutes) min" : "after \(Int(worked)) s"
        content.subtitle = blocked ? "Claude needs your OK to continue" : "Claude finished \(took)"
        let firstLine = conv.lastReply.components(separatedBy: "\n").first ?? ""
        content.body = String(firstLine.replacingOccurrences(of: "**", with: "").prefix(160))
        guard systemAlerts else {
            let id = conv.id
            Banner.show(title: content.title, subtitle: content.subtitle, body: content.body) { [weak self] in
                self?.request("api/focus", body: ["id": id])
            }
            note("banner for \(conv.id.prefix(8))")
            return
        }
        content.sound = .default
        content.userInfo = ["id": conv.id]
        let req = UNNotificationRequest(identifier: conv.id + "-\(Int(Date().timeIntervalSince1970))", content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req) { error in
            note("alert for \(conv.id.prefix(8)): \(error.map { String(describing: $0) } ?? "sent")")
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner, .sound])
    }

    // Clicking an alert brings that conversation's Terminal window forward.
    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        if let id = response.notification.request.content.userInfo["id"] as? String {
            DispatchQueue.main.async { self.request("api/focus", body: ["id": id]) }
        }
        done()
    }

    // MARK: menu bar

    func refreshStatusItem() {
        guard menuBarWanted else {
            if let item = statusItem { NSStatusBar.system.removeStatusItem(item); statusItem = nil }
            return
        }
        if statusItem == nil {
            let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
            let image = NSImage(systemSymbolName: "terminal", accessibilityDescription: "Claude Hub")
            image?.isTemplate = true
            item.button?.image = image
            item.button?.imagePosition = .imageLeading
            let menu = NSMenu()
            menu.delegate = self
            item.menu = menu
            statusItem = item
        }
        let working = conversations.filter { $0.status == "busy" }.count
        statusItem?.button?.title = working > 0 ? " \(working)" : ""
        statusItem?.button?.toolTip = working > 0 ? "Claude is working in \(working) conversation\(working == 1 ? "" : "s")" : "Claude Hub"
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        func header(_ text: String) {
            let item = NSMenuItem(title: text, action: nil, keyEquivalent: "")
            item.isEnabled = false
            menu.addItem(item)
        }
        func short(_ text: String) -> String { text.count > 52 ? String(text.prefix(50)) + "…" : text }

        let open = conversations.filter { $0.status != nil }
        if !open.isEmpty {
            header("Open now")
            for conv in open {
                let state = conv.status == "busy" ? "Working" : conv.status == "blocked" ? "Needs you" : "Waiting for you"
                let item = NSMenuItem(title: "\(short(conv.title))  ·  \(state)", action: #selector(focusConversation(_:)), keyEquivalent: "")
                item.target = self
                item.representedObject = conv.id
                item.image = NSImage(systemSymbolName: conv.status == "busy" ? "circle.dotted" : "circle.fill", accessibilityDescription: nil)
                menu.addItem(item)
            }
            menu.addItem(.separator())
        }
        let recent = conversations.filter { $0.status == nil && !$0.hidden }.prefix(6)
        if !recent.isEmpty {
            header("Resume")
            for conv in recent {
                let item = NSMenuItem(title: short(conv.title), action: #selector(resumeConversation(_:)), keyEquivalent: "")
                item.target = self
                item.representedObject = conv.id
                menu.addItem(item)
            }
            menu.addItem(.separator())
        }
        let home = NSHomeDirectory()
        let folderName = startFolder == home ? "~" : startFolder.replacingOccurrences(of: home + "/", with: "~/")
        let fresh = NSMenuItem(title: "New Conversation in \(folderName)", action: #selector(newConversation(_:)), keyEquivalent: "")
        fresh.target = self
        menu.addItem(fresh)
        let show = NSMenuItem(title: "Open Claude Hub", action: #selector(showWindow), keyEquivalent: "")
        show.target = self
        menu.addItem(show)
        menu.addItem(.separator())
        let alerts = NSMenuItem(title: "Alert Me When Claude Finishes", action: #selector(toggleAlerts(_:)), keyEquivalent: "")
        alerts.target = self
        alerts.state = notifyOn ? .on : .off
        menu.addItem(alerts)
        menu.addItem(withTitle: "Quit Claude Hub", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "")
    }

    @objc func focusConversation(_ sender: NSMenuItem) {
        guard let id = sender.representedObject as? String else { return }
        request("api/focus", body: ["id": id]) { [weak self] json in
            if json?["ok"] as? Bool != true { self?.showWindow() }
        }
    }

    @objc func resumeConversation(_ sender: NSMenuItem) {
        guard let id = sender.representedObject as? String else { return }
        request("api/resume", body: ["id": id]) { [weak self] json in
            if json?["ok"] as? Bool != true { self?.showWindow() }
        }
    }

    @objc func newConversation(_ sender: NSMenuItem) {
        request("api/new", body: ["cwd": startFolder]) { [weak self] json in
            if json?["ok"] as? Bool != true { self?.showWindow() }
        }
    }

    @objc func toggleAlerts(_ sender: NSMenuItem) {
        notifyOn.toggle()
    }

    // MARK: main menu

    func buildMainMenu() {
        let main = NSMenu()

        let appItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Claude Hub", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Claude Hub", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(withTitle: "Quit Claude Hub", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        main.addItem(appItem)

        let editItem = NSMenuItem()
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        main.addItem(editItem)

        let viewItem = NSMenuItem()
        let view = NSMenu(title: "View")
        let reloadItem = view.addItem(withTitle: "Reload", action: #selector(reload(_:)), keyEquivalent: "r")
        reloadItem.target = self
        viewItem.submenu = view
        main.addItem(viewItem)

        let windowItem = NSMenuItem()
        let windowMenu = NSMenu(title: "Window")
        windowMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windowItem.submenu = windowMenu
        main.addItem(windowItem)
        NSApp.windowsMenu = windowMenu

        NSApp.mainMenu = main
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
