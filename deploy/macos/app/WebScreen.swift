import AppKit
import SwiftUI
import WebKit

/// ControlDeck の画面。ログインは WebKit の保存場所に残る（ブラウザの分とは別）。
struct WebScreen: NSViewRepresentable {
    /// 変わるたびに読み直す。
    let reloadKey: Int

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.applicationNameForUserAgent = "ControlDeckMac"
        configuration.preferences.isElementFullscreenEnabled = true
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = context.coordinator
        view.uiDelegate = context.coordinator
        view.allowsBackForwardNavigationGestures = true
        view.underPageBackgroundColor = .windowBackgroundColor
        view.load(URLRequest(url: Settings.url))
        context.coordinator.key = reloadKey
        return view
    }

    func updateNSView(_ view: WKWebView, context: Context) {
        guard context.coordinator.key != reloadKey else { return }
        context.coordinator.key = reloadKey
        if view.url == nil { view.load(URLRequest(url: Settings.url)) } else { view.reload() }
    }

    /// 窓を閉じたら画面のメモリを返す。
    static func dismantleNSView(_ view: WKWebView, coordinator: Coordinator) {
        view.stopLoading()
        view.navigationDelegate = nil
        view.uiDelegate = nil
        view.loadHTMLString("", baseURL: nil)
    }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
        var key = 0

        private func isOurs(_ url: URL?) -> Bool {
            guard let url else { return false }
            return url.host == Settings.url.host && url.port == Settings.url.port && url.scheme == Settings.url.scheme
        }

        private func openOutside(_ url: URL?) {
            guard let url, ["http", "https", "mailto"].contains(url.scheme?.lowercased() ?? "") else { return }
            NSWorkspace.shared.open(url)
        }

        // ControlDeck 以外のページは、いつものブラウザで開く
        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
            if action.shouldPerformDownload { return .download }
            let url = action.request.url
            let inner = ["about", "blob", "data"].contains(url?.scheme ?? "")
            if action.targetFrame?.isMainFrame != true || isOurs(url) || inner { return .allow }
            openOutside(url)
            return .cancel
        }

        func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse) async -> WKNavigationResponsePolicy {
            let disposition = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? ""
            return disposition.lowercased().hasPrefix("attachment") || !response.canShowMIMEType ? .download : .allow
        }

        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            // 同じサーバの新しいタブは、この窓の中で開く
            if isOurs(action.request.url) { webView.load(action.request) } else { openOutside(action.request.url) }
            return nil
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { webView.reload() }

        // MARK: ファイル

        func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
        func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

        func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String) async -> URL? {
            let panel = NSSavePanel()
            panel.nameFieldStringValue = suggestedFilename
            guard panel.runModal() == .OK, let url = panel.url else { return nil }
            try? FileManager.default.removeItem(at: url)     // 置き換えてよいかは保存の窓が聞いている
            return url
        }

        func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
            if (error as NSError).code != NSURLErrorCancelled { alert("保存できませんでした", error.localizedDescription) }
        }

        func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo) async -> [URL]? {
            let panel = NSOpenPanel()
            panel.allowsMultipleSelection = parameters.allowsMultipleSelection
            panel.canChooseDirectories = parameters.allowsDirectories
            return panel.runModal() == .OK ? panel.urls : nil
        }

        // MARK: 確認の窓・マイク

        func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo) async {
            alert(message)
        }

        func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo) async -> Bool {
            alert(message, buttons: ["OK", "キャンセル"])
        }

        func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?,
                     initiatedByFrame frame: WKFrameInfo) async -> String? {
            let field = NSTextField(string: defaultText ?? "")
            field.frame = NSRect(x: 0, y: 0, width: 280, height: 24)
            return alert(prompt, buttons: ["OK", "キャンセル"], accessory: field) ? field.stringValue : nil
        }

        func webView(_ webView: WKWebView, decideMediaCapturePermissionsFor origin: WKSecurityOrigin,
                     initiatedBy frame: WKFrameInfo, type: WKMediaCaptureType) async -> WKPermissionDecision {
            // マイクだけ。使ってよいかは macOS の許可の窓でも聞かれる
            origin.host == Settings.url.host && type == .microphone ? .grant : .deny
        }

        @discardableResult
        private func alert(_ title: String, _ detail: String = "", buttons: [String] = ["OK"], accessory: NSView? = nil) -> Bool {
            let alert = NSAlert()
            alert.messageText = title
            alert.informativeText = detail
            buttons.forEach { alert.addButton(withTitle: $0) }
            alert.accessoryView = accessory
            return alert.runModal() == .alertFirstButtonReturn
        }
    }
}
