import MapKit
import SwiftUI

/// The Drive tab: where to, the route on a map, and the next turn. The same directions can be
/// started by voice ("take me to Home Depot"), which lands here too.
struct DriveView: View {
    @ObservedObject var navigator: Navigator
    @State private var destination = ""
    @State private var camera: MapCameraPosition = .userLocation(followsHeading: true, fallback: .automatic)
    @FocusState private var typing: Bool

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Map(position: $camera) {
                    UserAnnotation()
                    if let route = navigator.route {
                        MapPolyline(route.polyline).stroke(.blue, lineWidth: 6)
                    }
                }
                .mapControls { MapUserLocationButton() }
                if navigator.active {
                    turnPanel
                } else {
                    startPanel
                }
            }
            .navigationTitle(navigator.active ? navigator.destinationName : "Drive")
            .navigationBarTitleDisplayMode(.inline)
        }
    }

    private var turnPanel: some View {
        VStack(spacing: 10) {
            HStack(spacing: 16) {
                Image(systemName: navigator.arrowSymbol)
                    .font(.system(size: 44, weight: .bold))
                    .frame(width: 64)
                VStack(alignment: .leading, spacing: 2) {
                    Text(navigator.distanceText).font(.title2.weight(.semibold))
                    Text(navigator.instruction).font(.body).lineLimit(2)
                }
                Spacer()
            }
            HStack {
                if !navigator.etaText.isEmpty {
                    Text("Arrive \(navigator.etaText)").foregroundStyle(.secondary)
                }
                Spacer()
                Button("End", role: .destructive) { navigator.stop() }
                    .buttonStyle(.borderedProminent)
            }
        }
        .padding(16)
        .background(.bar)
    }

    private var startPanel: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                TextField("Where to?", text: $destination)
                    .textFieldStyle(.roundedBorder)
                    .focused($typing)
                    .submitLabel(.go)
                    .onSubmit(go)
                Button("Go", action: go)
                    .buttonStyle(.borderedProminent)
                    .disabled(destination.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            if !navigator.status.isEmpty {
                Text(navigator.status).font(.footnote).foregroundStyle(.secondary)
            }
            Text("Or tell Jarvis \u{201C}take me to…\u{201D}. With glasses mode on, turns are spoken in your ear and the next one shows on the display as it comes up.")
                .font(.footnote)
                .foregroundStyle(.secondary)
        }
        .padding(16)
        .background(.bar)
    }

    private func go() {
        typing = false
        let place = destination
        Task { await navigator.start(place) }
    }
}
