// Plays Jarvis's reply chunks in order from the orb, so his voice comes from where he is.
// Each chunk arrives as a complete WAV (Piper or Orpheus, whatever rate); "stop_audio" drops
// everything at once when Jack talks over him.
using System;
using System.Collections.Generic;
using UnityEngine;

[RequireComponent(typeof(AudioSource))]
public class SpeechPlayer : MonoBehaviour
{
    /// A chunk finished playing (tell Jarvis, so his record of what was heard stays honest).
    public event Action<int> OnPlayed;
    public float Level { get; private set; }
    public bool Busy => _source.isPlaying || _queue.Count > 0;

    readonly Queue<(int seq, AudioClip clip)> _queue = new Queue<(int, AudioClip)>();
    readonly float[] _probe = new float[256];
    AudioSource _source;
    int _current = -1;

    void Awake()
    {
        _source = GetComponent<AudioSource>();
        _source.playOnAwake = false;
        _source.spatialBlend = 1f;               // from the orb, not inside his head
        _source.rolloffMode = AudioRolloffMode.Linear;
        _source.minDistance = 0.5f;
        _source.maxDistance = 10f;
        _source.dopplerLevel = 0f;
    }

    public void Enqueue(int seq, byte[] wav)
    {
        var clip = Wav.ToClip(wav, "jarvis-" + seq);
        if (clip == null)
        {
            OnPlayed?.Invoke(seq);
            return;
        }
        _queue.Enqueue((seq, clip));
    }

    public void StopAll()
    {
        foreach (var (_, clip) in _queue) Destroy(clip);
        _queue.Clear();
        _source.Stop();
        _current = -1;
    }

    void Update()
    {
        if (!_source.isPlaying)
        {
            if (_current >= 0)
            {
                OnPlayed?.Invoke(_current);
                _current = -1;
                if (_source.clip != null) Destroy(_source.clip);
                _source.clip = null;
            }
            if (_queue.Count > 0)
            {
                var (seq, clip) = _queue.Dequeue();
                _source.clip = clip;
                _source.Play();
                _current = seq;
            }
        }
        var level = 0f;
        if (_source.isPlaying)
        {
            _source.GetOutputData(_probe, 0);
            var sum = 0f;
            foreach (var s in _probe) sum += s * s;
            level = Mathf.Sqrt(sum / _probe.Length);
        }
        Level = Mathf.Lerp(Level, level, 0.25f);
    }
}

public static class Wav
{
    /// A PCM16 WAV file as an AudioClip, or null if it isn't one.
    public static AudioClip ToClip(byte[] wav, string name)
    {
        if (wav == null || wav.Length < 44 || wav[0] != 'R' || wav[1] != 'I' || wav[2] != 'F' || wav[3] != 'F')
            return null;
        int channels = 1, rate = 22050, bits = 16, pos = 12;
        while (pos + 8 <= wav.Length)
        {
            var id = System.Text.Encoding.ASCII.GetString(wav, pos, 4);
            var size = BitConverter.ToInt32(wav, pos + 4);
            var body = pos + 8;
            if (id == "fmt ")
            {
                channels = BitConverter.ToInt16(wav, body + 2);
                rate = BitConverter.ToInt32(wav, body + 4);
                bits = BitConverter.ToInt16(wav, body + 14);
            }
            else if (id == "data")
            {
                if (bits != 16) return null;
                var count = Math.Min(size, wav.Length - body) / 2;
                var samples = new float[count];
                for (var i = 0; i < count; i++)
                    samples[i] = BitConverter.ToInt16(wav, body + i * 2) / 32768f;
                var clip = AudioClip.Create(name, count / channels, channels, rate, false);
                clip.SetData(samples, 0);
                return clip;
            }
            pos = body + size + (size & 1);
        }
        return null;
    }
}
