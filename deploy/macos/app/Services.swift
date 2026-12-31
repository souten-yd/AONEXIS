import Foundation
import Observation

/// launchd に登録した ControlDeck の部品 1 つ（~/Library/LaunchAgents/com.controldeck.<名前>.plist）。
struct Service: Identifiable, Equatable {
    let name: String
    let plist: URL
    let log: String?
    var pid: Int?
    var loaded: Bool

    var id: String { name }
    var label: String { "com.controldeck.\(name)" }
    var running: Bool { pid != nil }
    var title: String {
        switch name {
        case Settings.serviceName: "サーバ"
        default: name.hasSuffix("awake") ? "スリープ防止" : name
        }
    }
}

/// 組み立てのときに Info.plist へ書いた値。
enum Settings {
    static let url = URL(string: Bundle.main.object(forInfoDictionaryKey: "CDServerURL") as? String ?? "") ?? URL(string: "http://127.0.0.1:8765")!
    static let serviceName = Bundle.main.object(forInfoDictionaryKey: "CDServiceName") as? String ?? "web"
}

/// 部品の状態を見て、起動・停止する。サーバ本体は launchd が動かすので、このアプリを終了しても止まらない。
@MainActor @Observable
final class Services {
    private(set) var items: [Service] = []
    private(set) var healthy = false
    private(set) var checked = false
    private(set) var busy: Set<String> = []
    var message: String?

    var server: Service? { items.first { $0.name == Settings.serviceName } }
    var summary: String {
        if !checked { return "確認中です" }
        if healthy { return "動いています" }
        guard let server else { return "自動起動に登録されていません" }
        return server.running ? "起動しています…" : "止まっています"
    }

    /// 15 秒ごと。起動・停止の途中は 1 秒ごとに見る。
    func watch() async {
        while !Task.isCancelled {
            await refresh()
            let settling = !busy.isEmpty || (server?.running == true && !healthy)
            try? await Task.sleep(for: .seconds(settling ? 1 : 15))
        }
    }

    func refresh() async {
        let found = await Task.detached { Self.scan() }.value
        if found != items { items = found }
        var request = URLRequest(url: Settings.url.appending(path: "api/v1/health"), timeoutInterval: 3)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        let status = (try? await URLSession.shared.data(for: request))?.1 as? HTTPURLResponse
        let ok = status?.statusCode == 200
        if ok != healthy { healthy = ok }
        if !checked { checked = true }
    }

    func start(_ service: Service) {
        run(service, service.loaded ? ["kickstart", "\(Self.domain)/\(service.label)"]
                                    : ["bootstrap", Self.domain, service.plist.path])
    }

    /// 登録を外して止める（plist は残るので、次のログインか「起動」で戻る）。
    func stop(_ service: Service) { run(service, ["bootout", "\(Self.domain)/\(service.label)"]) }

    /// 終わりの処理をさせて止める。launchd がすぐ起動し直す。
    func restart(_ service: Service) { run(service, ["kill", "SIGTERM", "\(Self.domain)/\(service.label)"]) }

    private func run(_ service: Service, _ arguments: [String]) {
        guard busy.insert(service.name).inserted else { return }
        message = nil
        Task {
            let (code, output) = await Task.detached { Self.launchctl(arguments) }.value
            // bootout は止まり終える前に戻ることがある（EINPROGRESS = 36）
            if code != 0 && code != 36 { message = "\(service.title)を操作できませんでした: \(output)" }
            for _ in 0..<70 {
                await refresh()
                let now = items.first { $0.name == service.name }
                if arguments[0] == "bootout" ? now?.loaded != true : (now?.running == true && now?.pid != service.pid) { break }
                if code != 0 && code != 36 { break }
                try? await Task.sleep(for: .seconds(1))
            }
            busy.remove(service.name)
        }
    }

    nonisolated private static var domain: String { "gui/\(getuid())" }

    nonisolated private static func scan() -> [Service] {
        let folder = FileManager.default.homeDirectoryForCurrentUser.appending(path: "Library/LaunchAgents")
        let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
        return files.compactMap { file -> Service? in
            guard let hit = file.lastPathComponent.wholeMatch(of: /com\.controldeck\.([a-z][a-z0-9-]{0,30})\.plist/),
                  let data = try? Data(contentsOf: file),
                  let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
                  plist["KeepAlive"] as? Bool == true       // 時々流すだけの物（ログの整理など）は出さない
            else { return nil }
            let name = String(hit.1)
            let (code, output) = launchctl(["print", "\(domain)/com.controldeck.\(name)"])
            let pid = output.firstMatch(of: /\n\tpid = (\d+)/).flatMap { Int($0.1) }
            guard name != "llm" || pid != nil else { return nil }        // 前の形の Splash の常駐の残り。動いているときだけ、止められるように出す
            return Service(name: name, plist: file, log: plist["StandardOutPath"] as? String, pid: pid, loaded: code == 0)
        }.sorted { ($0.name != Settings.serviceName ? 1 : 0, $0.name) < ($1.name != Settings.serviceName ? 1 : 0, $1.name) }
    }

    nonisolated private static func launchctl(_ arguments: [String]) -> (Int32, String) {
        let process = Process(), pipe = Pipe()
        process.executableURL = URL(filePath: "/bin/launchctl")
        process.arguments = arguments
        process.standardOutput = pipe
        process.standardError = pipe
        do { try process.run() } catch { return (-1, error.localizedDescription) }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(decoding: data, as: UTF8.self).trimmingCharacters(in: .newlines))
    }
}
