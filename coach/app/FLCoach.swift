// FL Coach - a small always-on-top panel that shows the coach UI and keeps
// the coach engine (coach.py) running while it is open.
import Cocoa
import WebKit

let coachDir = (Bundle.main.object(forInfoDictionaryKey: "CoachDir") as? String)
    ?? (Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent().path)
let url = URL(string: "http://127.0.0.1:8765/")!

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate {
    var panel: NSPanel!
    var web: WKWebView!
    var engine: Process?

    func applicationDidFinishLaunching(_ note: Notification) {
        // The coach presses FL's "run last script" shortcut to read the piano
        // roll. macOS only allows that for apps the user has approved under
        // Accessibility; this shows the system prompt the first time.
        let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(opts)
        startEngine()
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let w: CGFloat = 400, h = min(screen.height - 40, 860)
        let frame = NSRect(x: screen.maxX - w - 12, y: screen.maxY - h - 12, width: w, height: h)
        panel = NSPanel(contentRect: frame,
                        styleMask: [.titled, .closable, .resizable, .miniaturizable, .utilityWindow, .nonactivatingPanel],
                        backing: .buffered, defer: false)
        panel.title = "FL Coach"
        panel.level = .floating                 // stays above FL Studio
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true     // clicking buttons does not pull focus off FL
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.minSize = NSSize(width: 340, height: 420)
        panel.setFrameAutosaveName("FLCoachPanel")
        panel.appearance = NSAppearance(named: .darkAqua)
        web = WKWebView(frame: panel.contentView!.bounds)
        web.autoresizingMask = [.width, .height]
        web.navigationDelegate = self
        web.setValue(false, forKey: "drawsBackground")
        panel.contentView!.addSubview(web)
        panel.backgroundColor = NSColor(red: 0.078, green: 0.09, blue: 0.11, alpha: 1)
        panel.orderFrontRegardless()
        load()
        buildMenu()
    }

    func buildMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem(); main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Quit FL Coach", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        let editItem = NSMenuItem(); main.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        NSApp.mainMenu = main
    }

    func startEngine() {
        // If a coach is already answering on the port, coach.py exits by itself.
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        p.arguments = ["-u", coachDir + "/coach.py"]
        p.currentDirectoryURL = URL(fileURLWithPath: coachDir)
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = (env["PATH"] ?? "/usr/bin:/bin") + ":/usr/local/bin:/opt/homebrew/bin:" + NSHomeDirectory() + "/.local/bin"
        p.environment = env
        if let log = FileHandle(forWritingAtPath: coachDir + "/coach.log") ?? {
            FileManager.default.createFile(atPath: coachDir + "/coach.log", contents: nil)
            return FileHandle(forWritingAtPath: coachDir + "/coach.log") }() {
            log.seekToEndOfFile()
            p.standardOutput = log; p.standardError = log
        }
        do { try p.run(); engine = p } catch { NSLog("FL Coach: could not start engine: \(error)") }
    }

    func load() { web.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)) }

    // The engine needs a moment to bind its port: retry until the page loads.
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { self.load() }
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ n: Notification) { engine?.terminate() }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)     // no Dock icon, never steals FL's menu bar
app.run()
