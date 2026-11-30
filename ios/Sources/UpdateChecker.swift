import Foundation
import UIKit

/// iOS 端的更新检查。
///
/// 苹果不允许一个 App 自己下载安装包再装回去（除非走 App Store / TestFlight / 企业签名），
/// 所以这里只能做到"发现新版本 → 提示 → 打开发布页"，用户拿 AltStore / Sideloadly 覆盖安装，
/// 角色和聊天记录都存在沙盒里，覆盖安装不会丢。
enum UpdateChecker {

    private static let api = "https://api.github.com/repos/damonuse/XiyuChat/releases/latest"
    private static let page = "https://github.com/damonuse/XiyuChat/releases/latest"
    private static let mirrors = [
        "https://gh-proxy.com/", "https://ghfast.top/", "https://ghproxy.net/", "https://gh-proxy.net/", ""
    ]

    static var currentVersion: String {
        (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "0.0.0"
    }

    /// 检查到新版本就回调 (版本号, 更新说明)，主线程执行。
    static func checkIfNeeded(_ found: @escaping (String, String) -> Void) {
        DispatchQueue.global(qos: .utility).async {
            guard let data = fetchLatest() else { return }
            guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let tag = obj["tag_name"] as? String else { return }
            let body = (obj["body"] as? String) ?? ""
            guard isNewer(tag, than: currentVersion) else { return }
            let note = body.count > 300 ? String(body.prefix(300)) + "…" : body
            DispatchQueue.main.async { found(tag, note) }
        }
    }

    static func openReleasePage() {
        if let url = URL(string: page) { UIApplication.shared.open(url) }
    }

    private static func fetchLatest() -> Data? {
        for m in mirrors {
            guard let url = URL(string: m + api) else { continue }
            var req = URLRequest(url: url, timeoutInterval: 15)
            req.setValue("XiyuChat-iOS", forHTTPHeaderField: "User-Agent")
            req.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
            let sem = DispatchSemaphore(value: 0)
            var out: Data?
            URLSession.shared.dataTask(with: req) { d, _, _ in
                out = d
                sem.signal()
            }.resume()
            _ = sem.wait(timeout: .now() + 20)
            if let d = out, !d.isEmpty { return d }
        }
        return nil
    }

    private static func nums(_ v: String) -> [Int] {
        var out = [0, 0, 0, 0]
        let parts = v.split(separator: ".").prefix(4)
        for (i, p) in parts.enumerated() {
            let digits = p.filter { $0.isNumber }
            out[i] = Int(digits) ?? 0
        }
        return out
    }

    private static func isNewer(_ remote: String, than local: String) -> Bool {
        let a = nums(remote), b = nums(local)
        for i in 0..<4 where a[i] != b[i] { return a[i] > b[i] }
        return false
    }
}
