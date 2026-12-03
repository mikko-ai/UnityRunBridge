using System;
using System.Collections.Concurrent;
using System.Net;
using System.IO;
using Mk.UnityAgentBridge.Editor.Routing;
using System.Threading;

namespace Mk.UnityAgentBridge.Editor.Host
{
    /// <summary>
    /// 网络承载：HttpListener 绑定、后台接受循环、以及跨线程到主线程的请求队列。
    /// 接受线程只负责入队并阻塞等待；实际路由分发在 <see cref="ProcessPendingRequests"/> 里由主线程
    /// （EditorApplication.update）执行——Unity API 必须在主线程调用。
    /// Phase 2 从旧单体 BridgeServer 拆出到 Host 独立文件；路由函数由 Host 注入以解耦管线。
    /// </summary>
    internal sealed class BridgeHttpHost
    {
        private readonly ConcurrentQueue<QueuedRequest> pendingRequests = new ConcurrentQueue<QueuedRequest>();
        private readonly ConcurrentQueue<QueuedRequest> previewRequests = new ConcurrentQueue<QueuedRequest>();
        private readonly Func<HttpListenerRequest, object> router;
        private readonly Action<HttpListenerResponse, BridgeBinaryResponse> writeBinary;

        private HttpListener listener;
        private Thread listenerThread;
        private volatile bool isRunning;
        private int previewRequestBusy;
        private sealed class WriterSlot { internal int Busy; }
        private readonly WriterSlot controlWriter = new WriterSlot(), previewWriter = new WriterSlot();

        public BridgeHttpHost(Func<HttpListenerRequest, object> router)
            : this(router, ResponseSerializer.WriteBinary) { }

        internal BridgeHttpHost(Func<HttpListenerRequest, object> router,
            Action<HttpListenerResponse, BridgeBinaryResponse> writeBinary)
        {
            this.router = router;
            this.writeBinary = writeBinary;
        }

        public bool IsRunning => isRunning;
        internal int PendingControlRequests => pendingRequests.Count;
        internal int PendingPreviewRequests => previewRequests.Count;

        /// <summary>尝试绑定单个前缀；成功返回 true 并启动接受线程，被占用返回 false 供调用方顺延端口。</summary>
        public bool TryStart(string prefix)
        {
            try
            {
                listener = new HttpListener();
                listener.Prefixes.Add(prefix);
                listener.Start();
                isRunning = true;

                listenerThread = new Thread(ListenLoop)
                {
                    IsBackground = true,
                    Name = "UnityAgentBridgeServer"
                };
                listenerThread.Start();
                return true;
            }
            catch (HttpListenerException)
            {
                listener?.Close();
                listener = null;
                isRunning = false;
                return false;
            }
        }

        public void Stop()
        {
            isRunning = false;

            if (listener != null)
            {
                listener.Stop();
                listener.Close();
                listener = null;
            }
        }

        public void ProcessPendingRequests()
        {
            while (pendingRequests.TryDequeue(out QueuedRequest request))
                Dispatch(request);
            // Watch is best-effort; a preview already waiting at the next tick must not run before
            // a pending control read/command. At most one preview request can wait.
            if (previewRequests.TryDequeue(out QueuedRequest preview))
                Dispatch(preview);
        }

        private void Dispatch(QueuedRequest request)
        {
            if (request.TimedOut)
            {
                request.Complete();
                return;
            }
            try
            {
                object payload = router(request.Context.Request);
                request.StatusCode = ResponseSerializer.ResolveStatusCode(payload);
                request.Payload = payload;
            }
            catch (Exception ex)
            {
                request.StatusCode = 500;
                request.Payload = BridgeResponse.Failure("internal_error", ex.Message);
            }
            finally
            {
                request.Complete();
            }
        }

        private void ListenLoop()
        {
            while (isRunning && listener != null && listener.IsListening)
            {
                try
                {
                    HttpListenerContext context = listener.GetContext();
                    if (context.Request.HttpMethod == "GET" &&
                        string.Equals(context.Request.Url?.AbsolutePath, "/vision/v1/preview", StringComparison.Ordinal))
                        QueuePreview(context);
                    else
                        HandleContext(context, pendingRequests);
                }
                catch (HttpListenerException)
                {
                    isRunning = false;
                }
                catch (ObjectDisposedException)
                {
                    isRunning = false;
                }
            }
        }

        private void QueuePreview(HttpListenerContext context)
        {
            if (Volatile.Read(ref previewWriter.Busy) != 0 ||
                Interlocked.CompareExchange(ref previewRequestBusy, 1, 0) != 0)
            {
                // Return only an empty response, without waiting for the main-thread route or a body write.
                context.Response.StatusCode = 429;
                context.Response.ContentLength64 = 0;
                try { context.Response.Close(); }
                catch (IOException) { }
                catch (HttpListenerException) { }
                catch (ObjectDisposedException) { }
                return;
            }
            ThreadPool.QueueUserWorkItem(_ =>
            {
                try { HandleContext(context, previewRequests); }
                catch (IOException) { }
                catch (HttpListenerException) { }
                catch (ObjectDisposedException) { }
                finally { Volatile.Write(ref previewRequestBusy, 0); }
            });
        }

        private void HandleContext(HttpListenerContext context, ConcurrentQueue<QueuedRequest> queue)
        {
            QueuedRequest request = new QueuedRequest(context);
            queue.Enqueue(request);

            if (!request.WaitForCompletion(TimeSpan.FromSeconds(30)))
            {
                request.TimedOut = true;
                ResponseSerializer.WriteJson(context.Response, 500, BridgeResponse.Failure("internal_error", "bridge request timed out"));
                return;
            }

            if (request.Payload is BridgeBinaryResponse binary)
            {
                // Each channel has one in-flight immutable frame, never a backlog. Watch cannot
                // occupy the writer slot used by the local control consumer.
                var writer = binary.IsPreview ? previewWriter : controlWriter;
                if (Interlocked.CompareExchange(ref writer.Busy, 1, 0) != 0)
                {
                    ResponseSerializer.WriteJson(context.Response, 429,
                        BridgeResponse.Failure("vision_backpressure", "已有帧正在传输，请读取下一帧"));
                    return;
                }

                ThreadPool.QueueUserWorkItem(_ =>
                {
                    try { writeBinary(context.Response, binary); }
                    catch (IOException) { }
                    catch (HttpListenerException) { }
                    catch (ObjectDisposedException) { }
                    finally
                    {
                        try { context.Response.Close(); }
                        catch (IOException) { }
                        catch (HttpListenerException) { }
                        catch (ObjectDisposedException) { }
                        finally { Volatile.Write(ref writer.Busy, 0); }
                    }
                });
                return;
            }

            ResponseSerializer.WriteJson(context.Response, request.StatusCode, request.Payload);
        }

        private sealed class QueuedRequest
        {
            public readonly HttpListenerContext Context;
            private readonly object completion = new object();
            private bool completed;
            public volatile bool TimedOut;
            public int StatusCode = 200;
            public object Payload = BridgeResponse.Success("ok", "ok");

            public QueuedRequest(HttpListenerContext context)
            {
                Context = context;
            }

            public bool WaitForCompletion(TimeSpan timeout)
            {
                lock (completion)
                    return completed || (Monitor.Wait(completion, timeout) && completed);
            }

            public void Complete()
            {
                lock (completion)
                {
                    completed = true;
                    Monitor.Pulse(completion);
                }
            }
        }
    }
}
