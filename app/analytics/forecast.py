"""调度层: 满溢趋势预测 (EMA + 最小二乘)+ 清运路线优化 (Google OR-Tools CVRPTW).

文档原文: “对各站点满溢状态建立时序序列, 采用移动平均/指数平滑方法预测满溢时间窗,
结合贪心策略生成当日清运顺序与路线建议”. 路线部分这里直接用 OR-Tools 求解,
比手写贪心更接近可落地的调度方案.
"""

from __future__ import annotations

from datetime import timedelta

from app.core.config import settings
from app.core.contracts import FillPrediction, FillSample, RoutePlan, RouteStop, Station
from app.core.utils import haversine_km, now


class EmaForecaster:
    """指数平滑 + 最小二乘斜率, 预测到达满溢阈值的时间窗."""

    name = "ema+linear"

    def predict(self, station: Station, samples: list[FillSample]) -> FillPrediction:
        threshold = settings.fill_forecast_threshold
        window = samples[-settings.forecast_window :]
        current = station.fill_ratio
        if window:
            alpha = settings.forecast_ema_alpha
            ema = window[0].fill_ratio
            for sample in window[1:]:
                ema = alpha * sample.fill_ratio + (1 - alpha) * ema
            current = round(max(ema, station.fill_ratio), 3)

        slope_per_hour = self._slope_per_hour(window)
        if current >= threshold:
            eta_minutes: float | None = 0.0
        elif slope_per_hour <= 0.002:
            eta_minutes = None
        else:
            eta_minutes = round((threshold - current) / slope_per_hour * 60, 1)

        confidence = 0.4
        if len(window) >= 5:
            confidence += 0.25
        if len(window) >= 12:
            confidence += 0.15
        if eta_minutes is not None and eta_minutes <= 240:
            confidence += 0.1
        confidence = min(round(confidence, 2), 0.95)

        return FillPrediction(
            station_id=station.id,
            station_name=station.name,
            current_fill=current,
            slope_per_hour=round(slope_per_hour, 3),
            eta_minutes=eta_minutes,
            predicted_full_at=now() + timedelta(minutes=eta_minutes) if eta_minutes is not None else None,
            confidence=confidence,
            method=self.name,
        )

    @staticmethod
    def _slope_per_hour(samples: list[FillSample]) -> float:
        if len(samples) < 3:
            return 0.0
        base = samples[0].ts
        xs = [(s.ts - base).total_seconds() / 3600 for s in samples]
        ys = [s.fill_ratio for s in samples]
        n = len(xs)
        mean_x = sum(xs) / n
        mean_y = sum(ys) / n
        denominator = sum((x - mean_x) ** 2 for x in xs)
        if denominator <= 0:
            return 0.0
        slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denominator
        return max(slope, 0.0)


def baseline_km(stations: dict[str, Station]) -> float:
    """定时定点基线: 从车库出发, 无差别跑遍全部站点."""
    if not stations:
        return 0.0
    cur = (settings.depot_lat, settings.depot_lng)
    total = 0.0
    for station in stations.values():
        total += haversine_km(cur[0], cur[1], station.lat, station.lng)
        cur = (station.lat, station.lng)
    return total


class OrtoolsRoutePlanner:
    """OR-Tools CVRPTW: 以预测满溢时间作为最迟到达时间窗, 最小化总里程."""

    name = "ortools-cvrptw"
    SPEED_KMH = 12.0    # 社区电瓶车
    SERVICE_MIN = 6.0   # 单站点装卸耗时
    HORIZON_MIN = 720

    def needed(self, predictions: list[FillPrediction], stations: dict[str, Station]) -> list[FillPrediction]:
        candidates = [p for p in predictions if p.station_id in stations]
        return [
            p
            for p in candidates
            if p.current_fill >= 0.6
            or p.eta_minutes == 0
            or (p.eta_minutes is not None and p.eta_minutes <= 180)
        ]

    def plan(self, predictions: list[FillPrediction], stations: dict[str, Station]) -> RoutePlan:
        needed = self.needed(predictions, stations)
        if not needed:
            return RoutePlan(now(), [], 0.0, 0.0, round(self._baseline_minutes(stations), 1), 0.0, "当前无需清运")

        from ortools.constraint_solver import pywrapcp, routing_enums_pb2

        ids = [p.station_id for p in needed]
        points = [(settings.depot_lat, settings.depot_lng)] + [
            (stations[sid].lat, stations[sid].lng) for sid in ids
        ]
        n = len(points)
        distance_km = [
            [haversine_km(points[i][0], points[i][1], points[j][0], points[j][1]) for j in range(n)]
            for i in range(n)
        ]
        travel_min = [
            [
                int(round(distance_km[i][j] / self.SPEED_KMH * 60)) + (0 if i == 0 else int(self.SERVICE_MIN))
                for j in range(n)
            ]
            for i in range(n)
        ]

        manager = pywrapcp.RoutingIndexManager(n, 1, 0)
        routing = pywrapcp.RoutingModel(manager)

        def distance_callback(from_index: int, to_index: int) -> int:
            i, j = manager.IndexToNode(from_index), manager.IndexToNode(to_index)
            return int(round(distance_km[i][j] * 1000))

        def time_callback(from_index: int, to_index: int) -> int:
            i, j = manager.IndexToNode(from_index), manager.IndexToNode(to_index)
            return travel_min[i][j]

        distance_cb = routing.RegisterTransitCallback(distance_callback)
        time_cb = routing.RegisterTransitCallback(time_callback)
        routing.SetArcCostEvaluatorOfAllVehicles(distance_cb)
        routing.AddDimension(time_cb, 60, self.HORIZON_MIN, False, "Time")
        time_dim = routing.GetDimensionOrDie("Time")

        for index, prediction in enumerate(needed, start=1):
            eta = prediction.eta_minutes if prediction.eta_minutes is not None else 240.0
            latest = int(min(self.HORIZON_MIN, max(60, eta + 30)))
            time_dim.CumulVar(manager.NodeToIndex(index)).SetRange(0, latest)
        time_dim.CumulVar(routing.Start(0)).SetRange(0, 480)
        time_dim.CumulVar(routing.End(0)).SetRange(0, self.HORIZON_MIN)

        search = pywrapcp.DefaultRoutingSearchParameters()
        search.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
        # 小规模站点集: 首解贪心已与长时间 GLS 同质量, 没必要为每条路线固定烧掉求解预算;
        # 仅在站点数达到阈值时启用 GLS, 且预算走配置而非硬编码 1.5s.
        if len(needed) >= settings.route_solver_gls_min_stops:
            search.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
            search.time_limit.FromMilliseconds(max(1, settings.route_solver_time_limit_ms))

        solution = routing.SolveWithParameters(search)
        if solution is None:
            raise RuntimeError("OR-Tools 未找到满足满溢时间窗的路线，请检查站点距离/时间窗参数")

        stops: list[RouteStop] = []
        total_km = 0.0
        index = routing.Start(0)
        order = 0
        prev_node = 0
        while not routing.IsEnd(index):
            node = manager.IndexToNode(index)
            if node != 0:
                order += 1
                prediction = needed[node - 1]
                station = stations[prediction.station_id]
                arrival = solution.Min(time_dim.CumulVar(index))
                leg = distance_km[prev_node][node]
                total_km += leg
                stops.append(
                    RouteStop(
                        order=order,
                        station_id=station.id,
                        station_name=station.name,
                        eta_minutes=float(arrival),
                        predicted_full_at=prediction.predicted_full_at,
                        distance_km=round(leg, 3),
                        urgency=prediction.current_fill,
                    )
                )
                prev_node = node
            index = solution.Value(routing.NextVar(index))
        total_km += distance_km[prev_node][0]

        baseline_minutes = self._baseline_minutes(stations)
        estimated = total_km / self.SPEED_KMH * 60 + self.SERVICE_MIN * len(stops)
        return RoutePlan(
            created_at=now(),
            stops=stops,
            total_distance_km=round(total_km, 3),
            estimated_minutes=round(estimated, 1),
            baseline_minutes=round(baseline_minutes, 1),
            saved_minutes=round(max(baseline_minutes - estimated, 0.0), 1),
            note=(
                f"OR-Tools CVRPTW（满溢时间窗约束，最小化里程）：安排 {len(stops)}/{len(stations)} 个需清运站点；"
                "基线为定时定点全站点无差别巡回"
            ),
        )

    def _baseline_minutes(self, stations: dict[str, Station]) -> float:
        return baseline_km(stations) / self.SPEED_KMH * 60 + self.SERVICE_MIN * len(stations)


def build_route_planner() -> OrtoolsRoutePlanner:
    return OrtoolsRoutePlanner()
