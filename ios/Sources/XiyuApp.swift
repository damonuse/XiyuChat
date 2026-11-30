import SwiftUI

@main
struct XiyuApp: App {
    @State private var updateVersion = ""
    @State private var updateNote = ""
    @State private var showUpdate = false

    var body: some Scene {
        WindowGroup {
            ChatView()
                .task {
                    UpdateChecker.checkIfNeeded { version, note in
                        updateVersion = version
                        updateNote = note
                        showUpdate = true
                    }
                }
                .alert("发现新版本 " + updateVersion, isPresented: $showUpdate) {
                    Button("打开发布页") { UpdateChecker.openReleasePage() }
                    Button("以后再说", role: .cancel) {}
                } message: {
                    Text("当前 " + UpdateChecker.currentVersion + "\n\n" + updateNote + "\n\niOS 需要重新安装 IPA：发布页下载后用 AltStore / Sideloadly 覆盖安装，聊天记录和角色都保留。")
                }
        }
    }
}
