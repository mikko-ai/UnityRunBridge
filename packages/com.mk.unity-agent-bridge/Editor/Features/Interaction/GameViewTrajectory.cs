using System;
using Mk.UnityAgentBridge.Editor.Json;
using UnityEngine;

namespace Mk.UnityAgentBridge.Editor.Interaction
{
    internal sealed class GameViewTrajectory
    {
        private readonly struct Point
        {
            internal readonly int At;
            internal readonly Vector2 Position;

            internal Point(int at, Vector2 position)
            {
                At = at;
                Position = position;
            }
        }

        private readonly Point[] points;
        internal Vector2Int Size { get; }
        internal int DurationMs => points[points.Length - 1].At;

        private GameViewTrajectory(Vector2Int size, Point[] points)
        {
            Size = size;
            this.points = points;
        }

        internal static bool TryRead(JsonValue body, out GameViewTrajectory trajectory)
        {
            trajectory = null;
            if (body == null || !ReadInteger(body, "referenceWidth", 1, 16384, out int width)
                || !ReadInteger(body, "referenceHeight", 1, 16384, out int height)
                || !body.TryGet("points", out JsonValue list) || !list.IsArray || list.Count < 2 || list.Count > 128)
                return false;

            var points = new Point[list.Count];
            int previous = -1;
            for (int i = 0; i < list.Count; i++)
            {
                JsonValue entry = list[i];
                if (!ReadInteger(entry, "atMs", 0, 10000, out int at) || (i == 0 ? at != 0 : at <= previous)
                    || !entry.TryGetDouble("x", out double x) || !(x >= 0 && x <= width - 1)
                    || !entry.TryGetDouble("y", out double y) || !(y >= 0 && y <= height - 1))
                    return false;
                points[i] = new Point(at, new Vector2((float)x, (float)y));
                previous = at;
            }
            if (previous < 100)
                return false;
            trajectory = new GameViewTrajectory(new Vector2Int(width, height), points);
            return true;
        }

        internal Vector2 Sample(double elapsedMs)
        {
            for (int i = 1; i < points.Length; i++)
            {
                Point right = points[i];
                if (elapsedMs > right.At)
                    continue;
                Point left = points[i - 1];
                return Vector2.Lerp(left.Position, right.Position, (float)((elapsedMs - left.At) / (right.At - left.At)));
            }
            return points[points.Length - 1].Position;
        }

        internal Vector2 ToPlayer(Vector2 position) => new Vector2(position.x, Size.y - 1 - position.y);

        private static bool ReadInteger(JsonValue body, string key, int min, int max, out int result)
        {
            result = 0;
            if (!body.TryGetDouble(key, out double value) || !(value >= min && value <= max)
                || value != Math.Truncate(value))
                return false;
            result = (int)value;
            return true;
        }
    }
}
