import SwiftUI

struct ContentView: View {
    @EnvironmentObject var bridge: Bridge
    @State private var showManual = false

    var body: some View {
        ScrollView {
            VStack(spacing: 18) {
                Text("SilentPods")
                    .font(.largeTitle.bold())
                    .padding(.top, 8)

                statusCard

                if !bridge.prompt.isEmpty {
                    Text(bridge.prompt)
                        .font(.title2.weight(.semibold))
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: .infinity)
                }

                if !bridge.lastWord.isEmpty {
                    VStack(spacing: 2) {
                        Text("Last word")
                            .font(.caption)
                            .foregroundColor(.secondary)
                        Text(bridge.lastWord)
                            .font(.system(size: 40, weight: .bold, design: .rounded))
                            .foregroundColor(bridge.lastWordOK ? .primary : .secondary)
                    }
                }

                holdButton

                Text("Wear one AirPod, always in the same ear, and keep your head still. Keep this app open; the screen stays on by itself.")
                    .font(.footnote)
                    .foregroundColor(.secondary)
                    .multilineTextAlignment(.center)

                manualSection
            }
            .padding(.horizontal, 20)
            .padding(.bottom, 30)
        }
    }

    private var statusCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            row(ok: bridge.airpodsStreaming,
                title: bridge.airpodsStreaming ? "AirPods: \(bridge.rate) readings/s\(budText)" : "AirPods: not detected",
                detail: bridge.motionProblem ?? (bridge.airpodsStreaming ? nil :
                    "Put both AirPods in and connect them to this iPhone. AirPods Pro, AirPods 3/4 or AirPods Max are needed."))
            row(ok: bridge.pcName != nil,
                title: bridge.pcName.map { "PC: connected to \($0)" } ?? "PC: not connected",
                detail: bridge.pcName == nil ? bridge.searchText : nil)
        }
        .padding()
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 16).fill(Color(.secondarySystemBackground)))
    }

    private var budText: String {
        switch bridge.sensorBud {
        case "left": return " · left AirPod"
        case "right": return " · right AirPod"
        default: return ""
        }
    }

    private func row(ok: Bool, title: String, detail: String?) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: ok ? "checkmark.circle.fill" : "circle.dashed")
                .foregroundColor(ok ? .green : .orange)
                .font(.title3)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(.headline)
                if let detail = detail {
                    Text(detail).font(.subheadline).foregroundColor(.secondary)
                }
            }
        }
    }

    private var holdButton: some View {
        let active = bridge.holding || bridge.pcCapturing
        return ZStack {
            Circle()
                .fill(active ? Color.red : Color.accentColor)
                .shadow(radius: active ? 2 : 8)
            VStack(spacing: 6) {
                Image(systemName: active ? "waveform" : "mouth")
                    .font(.system(size: 44, weight: .semibold))
                Text(active ? "Listening…" : "Hold while\nmouthing")
                    .font(.title3.weight(.semibold))
                    .multilineTextAlignment(.center)
            }
            .foregroundColor(.white)
        }
        .frame(width: 210, height: 210)
        .scaleEffect(bridge.holding ? 0.95 : 1)
        .animation(.easeOut(duration: 0.12), value: bridge.holding)
        .gesture(
            DragGesture(minimumDistance: 0)
                .onChanged { _ in bridge.setHolding(true) }
                .onEnded { _ in bridge.setHolding(false) }
        )
        .accessibilityLabel("Hold while mouthing a word")
    }

    private var manualSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Button(showManual ? "Hide connection settings" : "PC not found? Connection settings") {
                showManual.toggle()
            }
            .font(.subheadline)

            if showManual {
                Text("Easiest: open the Camera app and point it at the QR code on the PC. Or type the address the PC shows:")
                    .font(.footnote)
                    .foregroundColor(.secondary)
                TextField("e.g. 192.168.1.20", text: $bridge.manualHost)
                    .keyboardType(.numbersAndPunctuation)
                    .textInputAutocapitalization(.never)
                    .disableAutocorrection(true)
                    .textFieldStyle(.roundedBorder)
                HStack {
                    Button("Connect") { bridge.reconnect() }
                        .buttonStyle(.borderedProminent)
                    Button("Find automatically") { bridge.useAutomatic() }
                        .buttonStyle(.bordered)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
