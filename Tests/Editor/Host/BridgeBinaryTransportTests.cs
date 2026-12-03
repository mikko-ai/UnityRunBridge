using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Mk.UnityAgentBridge.Editor.Host;
using Mk.UnityAgentBridge.Editor.Routing;
using NUnit.Framework;

namespace Mk.UnityAgentBridge.Editor.Tests.Host
{
    public sealed class BridgeBinaryTransportTests
    {
        private const string PreviewPath = "vision/v1/preview";
        private sealed class Reply
        {
            internal int Status;
            internal string Format, CacheControl, FrameId;
            internal byte[] Bytes;
        }

        [TestCase(false)]
        [TestCase(true)]
        public void SlowFrameWriterDoesNotBlockTheOtherChannelOrControl_AndBusyFrameIsNotQueued(bool blockPreview)
        {
            var openPort = new TcpListener(IPAddress.Loopback, 0);
            openPort.Start();
            int port = ((IPEndPoint)openPort.LocalEndpoint).Port;
            openPort.Stop();
            string prefix = "http://127.0.0.1:" + port + "/";
            byte[] expected = { 5, 217, 0, 255, 5, 0, 255, 77 };
            using (var writerEntered = new ManualResetEventSlim())
            using (var releaseWriter = new ManualResetEventSlim())
            {
                var host = new BridgeHttpHost(
                    request => request.Url.AbsolutePath == "/frame" || request.Url.AbsolutePath == "/" + PreviewPath
                        ? (object)new BridgeBinaryResponse(expected, new Dictionary<string, string> { ["X-Vision-Frame"] = "9" },
                            isPreview: request.Url.AbsolutePath == "/" + PreviewPath)
                        : BridgeResponse.Success("control_ready", "ok"),
                    (response, payload) =>
                    {
                        if (payload.IsPreview == blockPreview)
                        {
                            writerEntered.Set();
                            releaseWriter.Wait(TimeSpan.FromSeconds(5));
                        }
                        ResponseSerializer.WriteBinary(response, payload);
                    });
                try
                {
                    Assert.That(host.TryStart(prefix), Is.True);
                    string blocked = prefix + (blockPreview ? PreviewPath : "frame");
                    string independent = prefix + (blockPreview ? "frame" : PreviewPath);
                    var written = Task.Run(() => Fetch(blocked));
                    Pump(host, () => writerEntered.IsSet);
                    var control = Task.Run(() => Fetch(prefix + "control"));
                    var anotherChannel = Task.Run(() => Fetch(independent));
                    var full = Task.Run(() => Fetch(blocked));
                    Pump(host, () => control.IsCompleted && full.IsCompleted && anotherChannel.IsCompleted);
                    Assert.That(written.IsCompleted, Is.False);
                    Assert.That(control.GetAwaiter().GetResult().Status, Is.EqualTo(200));
                    Assert.That(Encoding.UTF8.GetString(control.Result.Bytes), Does.Contain("control_ready"));
                    Assert.That(full.GetAwaiter().GetResult().Status, Is.EqualTo(429));
                    Assert.That(anotherChannel.GetAwaiter().GetResult().Status, Is.EqualTo(200));
                    if (blockPreview) Assert.That(full.Result.Bytes, Is.Empty);
                    else Assert.That(Encoding.UTF8.GetString(full.Result.Bytes), Does.Contain("vision_backpressure"));
                    releaseWriter.Set();
                    Pump(host, () => written.IsCompleted);
                    var reply = written.GetAwaiter().GetResult();
                    Assert.That(reply.Status, Is.EqualTo(200));
                    Assert.That(reply.Format, Is.EqualTo("application/octet-stream"));
                    Assert.That(reply.CacheControl, Is.EqualTo("no-store"));
                    Assert.That(reply.FrameId, Is.EqualTo("9"));
                    Assert.That(reply.Bytes, Is.EqualTo(expected));
                }
                finally
                {
                    releaseWriter.Set();
                    host.Stop();
                }
            }
        }

        [Test]
        public void PreviewWaitingFirstDoesNotBlockIntakeAndControlRunsFirstOnTheMainThread()
        {
            var port = new TcpListener(IPAddress.Loopback, 0);
            port.Start();
            string prefix = $"http://127.0.0.1:{((IPEndPoint)port.LocalEndpoint).Port}/";
            port.Stop();
            var calls = new List<string>();
            var host = new BridgeHttpHost(request =>
            {
                calls.Add(request.Url.AbsolutePath);
                return BridgeResponse.Success("ok", "routed");
            });
            try
            {
                Assert.That(host.TryStart(prefix), Is.True);
                var preview = Task.Run(() => Fetch(prefix + PreviewPath));
                Assert.That(SpinWait.SpinUntil(() => host.PendingPreviewRequests == 1, 1500), Is.True);
                var control = Task.Run(() => Fetch(prefix + "control"));
                Assert.That(SpinWait.SpinUntil(() => host.PendingControlRequests == 1, 1500), Is.True);
                Assert.That(calls, Is.Empty);
                Pump(host, () => preview.IsCompleted && control.IsCompleted);
                Assert.That(calls, Is.EqualTo(new[] { "/control", "/" + PreviewPath }));
                Assert.That(preview.Result.Status, Is.EqualTo(200));
                Assert.That(control.Result.Status, Is.EqualTo(200));
            }
            finally
            {
                host.ProcessPendingRequests();
                host.Stop();
            }
        }

        private static void Pump(BridgeHttpHost host, Func<bool> ready)
        {
            var timeout = Stopwatch.StartNew();
            while (!ready())
            {
                host.ProcessPendingRequests();
                if (timeout.Elapsed.TotalSeconds > 3)
                    Assert.Fail("Loopback transport did not complete the expected operation.");
                Thread.Sleep(2);
            }
        }

        private static Reply Fetch(string uri)
        {
            var request = (HttpWebRequest)WebRequest.Create(uri);
            request.Proxy = null;
            request.Timeout = request.ReadWriteTimeout = 4000;
            HttpWebResponse response;
            try { response = (HttpWebResponse)request.GetResponse(); }
            catch (WebException ex) when (ex.Response is HttpWebResponse error) { response = error; }

            using (response)
            using (var bytes = new MemoryStream())
            {
                response.GetResponseStream().CopyTo(bytes);
                return new Reply {
                    Status = (int)response.StatusCode, Format = response.ContentType,
                    CacheControl = response.Headers["Cache-Control"], FrameId = response.Headers["X-Vision-Frame"],
                    Bytes = bytes.ToArray(),
                };
            }
        }
    }
}
