import AppKit
import SwiftUI

@main
struct ControlDeckApp: App {
    @State private var services = Services()
    @State private var reloadKey = 0

    var body: some Scene {
        Window("ControlDeck", id: "main") {
            MainScreen(services: services, reloadKey: $reloadKey)
                .frame(minWidth: 420, minHeight: 480)
        }
        .defaultSize(width: 1280, height: 860)
        .commands {
            CommandGroup(replacing: .newItem) {}
            CommandGroup(before: .toolbar) {
                Button("読み直す") { reloadKey += 1 }.keyboardShortcut("r")
                Button("ブラウザで開く") { NSWorkspace.shared.open(Settings.url) }.keyboardShortcut("b", modifiers: [.command, .shift])
            }
        }

        MenuBarExtra {
            ServiceMenu(services: services)
        } label: {
            Image(systemName: services.healthy ? "square.grid.2x2.fill" : "exclamationmark.triangle")
                .accessibilityLabel("ControlDeck \(services.summary)")
                .task { await services.watch() }
        }
    }
}

struct MainScreen: View {
    let services: Services
    @Binding var reloadKey: Int
    /// 一度開けたら、短い切断では画面を消さない（入力の途中を守る。切断の表示は Web の画面が出す）。
    @State private var opened = false

    var body: some View {
        Group {
            if opened {
                WebScreen(reloadKey: reloadKey)
            } else {
                ContentUnavailableView {
                    Label("サーバは\(services.summary)", systemImage: "server.rack")
                } description: {
                    Text(services.message ?? Settings.url.absoluteString)
                } actions: {
                    if let server = services.server, !server.running {
                        Button("起動する") { services.start(server) }
                            .buttonStyle(.borderedProminent)
                            .disabled(services.busy.contains(server.name))
                    }
                }
            }
        }
        .onChange(of: services.healthy, initial: true) { if services.healthy { opened = true } }
        .onDisappear { opened = false }
        .onAppear { if services.healthy { opened = true } }
    }
}

struct ServiceMenu: View {
    let services: Services
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        Button("ControlDeck を開く") {
            openWindow(id: "main")
            NSApp.activate()
        }
        Button("ブラウザで開く") { NSWorkspace.shared.open(Settings.url) }
        Divider()
        Text("サーバは\(services.summary)")
        if let message = services.message { Text(message) }
        ForEach(services.items) { service in
            Menu("\(service.title)：\(state(service))") {
                if service.running {
                    Button("起動し直す") { if confirm("\(service.title)を起動し直しますか？", "使っている途中の処理は止まります。", "起動し直す") { services.restart(service) } }
                    Button("止める") { if confirm("\(service.title)を止めますか？", "次に「起動する」を選ぶか、Mac にログインし直すまで止まったままです。", "止める") { services.stop(service) } }
                } else {
                    Button("起動する") { services.start(service) }
                }
                if let log = service.log {
                    Divider()
                    Button("ログを開く") { NSWorkspace.shared.open(URL(filePath: log)) }
                }
            }
            .disabled(services.busy.contains(service.name))
        }
        Divider()
        Button("このアプリを終了（サーバは動き続けます）") { NSApp.terminate(nil) }
    }

    private func state(_ service: Service) -> String {
        if services.busy.contains(service.name) { return "処理中" }
        return service.running ? "動作中" : "停止中"
    }

    private func confirm(_ title: String, _ detail: String, _ action: String) -> Bool {
        NSApp.activate()
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = detail
        alert.addButton(withTitle: action)
        alert.addButton(withTitle: "キャンセル")
        return alert.runModal() == .alertFirstButtonReturn
    }
}
