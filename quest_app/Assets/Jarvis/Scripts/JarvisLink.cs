// The headset's one connection to Jarvis: the live voice WebSocket (/api/live on JarvisWeb,
// assistant/core/live_voice.py has the protocol). Everything arrives on a background thread and
// is handed to the main thread through Dispatch(), which JarvisApp calls every frame.
using System;
using System.Collections.Concurrent;
using System.IO;
using System.Net.WebSockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;

public class JarvisLink : IDisposable
{
    /// A control message from Jarvis (state, hearing, heard, stop_audio, ended, ready...).
    public event Action<JObject> OnMessage;
    /// One spoken chunk: seq, caption text, WAV bytes (null when Jarvis has no voice available).
    public event Action<int, string, byte[]> OnSay;
    /// The socket closed; true when Jarvis refused the token (re-pair).
    public event Action<bool> OnClosed;

    readonly ConcurrentQueue<Action> _main = new ConcurrentQueue<Action>();
    readonly SemaphoreSlim _sendLock = new SemaphoreSlim(1, 1);
    ClientWebSocket _ws;
    CancellationTokenSource _cts;

    public bool Connected => _ws != null && _ws.State == WebSocketState.Open;
    static readonly TimeSpan ConnectTimeout = TimeSpan.FromSeconds(10);

    /// Connects; throws on failure. An UnauthorizedAccessException means the token was refused.
    public async Task Connect(string url, string token)
    {
        Dispose();
        _cts = new CancellationTokenSource();
        _ws = new ClientWebSocket();
        _ws.Options.SetRequestHeader("Authorization", "Bearer " + token);
        _ws.Options.KeepAliveInterval = TimeSpan.FromSeconds(15);
        // With the headset's Tailscale down the connect never answers (it hung for minutes on
        // 2026-10-11 with the orb saying nothing), so give up after ConnectTimeout and say why.
        using (var attempt = CancellationTokenSource.CreateLinkedTokenSource(_cts.Token))
        {
            attempt.CancelAfter(ConnectTimeout);
            try
            {
                await _ws.ConnectAsync(new Uri(url), attempt.Token);
            }
            catch (Exception e) when (e.ToString().Contains("403") || e.ToString().Contains("4401"))
            {
                // Jarvis closes before accepting an unknown or revoked device: the handshake fails
                // with 403 rather than a close frame.
                throw new UnauthorizedAccessException("Jarvis refused this headset's token", e);
            }
            catch (Exception e) when (attempt.IsCancellationRequested && !_cts.IsCancellationRequested)
            {
                throw new TimeoutException("no answer from Jarvis", e);
            }
        }
        var ws = _ws;
        var token_ = _cts.Token;
        _ = Task.Run(() => ReceiveLoop(ws, token_));
    }

    async Task ReceiveLoop(ClientWebSocket ws, CancellationToken ct)
    {
        var buffer = new byte[64 * 1024];
        JObject pendingSay = null;
        var refused = false;
        try
        {
            while (ws.State == WebSocketState.Open && !ct.IsCancellationRequested)
            {
                using (var ms = new MemoryStream())
                {
                    WebSocketReceiveResult r;
                    do
                    {
                        r = await ws.ReceiveAsync(new ArraySegment<byte>(buffer), ct);
                        if (r.MessageType == WebSocketMessageType.Close)
                        {
                            refused = ws.CloseStatus.HasValue && (int)ws.CloseStatus.Value == 4401;
                            return;
                        }
                        ms.Write(buffer, 0, r.Count);
                    } while (!r.EndOfMessage);

                    if (r.MessageType == WebSocketMessageType.Text)
                    {
                        var msg = JObject.Parse(Encoding.UTF8.GetString(ms.ToArray()));
                        if ((string)msg["type"] == "say")
                        {
                            if ((bool?)msg["audio"] == true)
                            {
                                pendingSay = msg;          // its WAV is the next binary message
                                continue;
                            }
                            var seq = (int)msg["seq"];
                            var text = (string)msg["text"];
                            _main.Enqueue(() => OnSay?.Invoke(seq, text, null));
                            continue;
                        }
                        _main.Enqueue(() => OnMessage?.Invoke(msg));
                    }
                    else if (pendingSay != null)
                    {
                        var seq = (int)pendingSay["seq"];
                        var text = (string)pendingSay["text"];
                        var wav = ms.ToArray();
                        pendingSay = null;
                        _main.Enqueue(() => OnSay?.Invoke(seq, text, wav));
                    }
                }
            }
        }
        catch (Exception e) when (!(e is OperationCanceledException))
        {
            Debug.LogWarning("[Jarvis] connection lost: " + e.Message);
        }
        finally
        {
            var why = refused;
            _main.Enqueue(() => OnClosed?.Invoke(why));
        }
    }

    public void Send(object control)
    {
        var json = control is string s ? s : JsonConvert.SerializeObject(control);
        _ = SendRaw(Encoding.UTF8.GetBytes(json), WebSocketMessageType.Text);
    }

    public void SendAudio(byte[] pcm16) => _ = SendRaw(pcm16, WebSocketMessageType.Binary);

    async Task SendRaw(byte[] data, WebSocketMessageType kind)
    {
        var ws = _ws;
        if (ws == null || ws.State != WebSocketState.Open) return;
        await _sendLock.WaitAsync();
        try
        {
            if (ws.State == WebSocketState.Open)
                await ws.SendAsync(new ArraySegment<byte>(data), kind, true, _cts.Token);
        }
        catch (Exception e)
        {
            Debug.LogWarning("[Jarvis] send failed: " + e.Message);
        }
        finally
        {
            _sendLock.Release();
        }
    }

    /// Runs queued callbacks on the calling (main) thread.
    public void Dispatch()
    {
        while (_main.TryDequeue(out var action))
        {
            try { action(); }
            catch (Exception e) { Debug.LogException(e); }
        }
    }

    public void Dispose()
    {
        try { _cts?.Cancel(); } catch { }
        try { _ws?.Abort(); _ws?.Dispose(); } catch { }
        _ws = null;
    }
}
