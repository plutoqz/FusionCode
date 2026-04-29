#include "../include/threading.h"

#include <boost/geometry.hpp>
#include <boost/geometry/geometries/box.hpp>
#include <boost/geometry/geometries/point_xy.hpp>
#include <boost/geometry/index/rtree.hpp>

#include <algorithm>
#include <cmath>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <limits>
#include <map>
#include <numeric>
#include <set>
#include <sstream>
#include <unordered_map>
#include <unordered_set>
namespace fs = std::filesystem;
namespace bg = boost::geometry;
namespace bgi = boost::geometry::index;

using BGPoint = bg::model::point<double, 2, bg::cs::cartesian>;
using BGBox = bg::model::box<BGPoint>;
using RoadIndexValue = std::pair<BGBox, int>;

struct StagedOneToOneMatch {
    int poly1_id = -1;
    int poly2_id = -1;
    double iou = 0.0;
    double coverage1 = 0.0;
    double coverage2 = 0.0;
    double area_ratio = 0.0;
    double area_similarity = 0.0;
    double cover_small = 0.0;
    double strict_score = 0.0;
    int fan_degree1 = 0;
    int fan_degree2 = 0;
    double weight = 0.0;
};

double polygon_area_abs(const Polygon_wh& poly) {
    double area = std::abs(to_double(poly.outer_boundary().area()));
    for (const auto& hole : poly.holes()) {
        area -= std::abs(to_double(hole.area()));
    }
    return std::max(area, 0.0);
}

double intersection_area_abs_outer(const Polygon_wh& poly1, const Polygon_wh& poly2) {
    std::vector<CGAL_Polygon_wh> intersections;
    CGAL::intersection(poly1.outer_boundary(), poly2.outer_boundary(), std::back_inserter(intersections));

    double area = 0.0;
    for (const auto& intersection : intersections) {
        double intersection_area = std::abs(to_double(intersection.outer_boundary().area()));
        for (const auto& hole : intersection.holes()) {
            intersection_area -= std::abs(to_double(hole.area()));
        }
        area += std::max(intersection_area, 0.0);
    }
    return area;
}

std::vector<StagedOneToOneMatch> find_staged_1to1_matches(
        std::vector<Polygon_wh>& polys1,
        std::vector<Polygon_wh>& polys2,
        double lambda,
        const CommandLineOptions& options) {
    struct Candidate {
        int i = -1;
        int j = -1;
        double iou = 0.0;
        double coverage1 = 0.0;
        double coverage2 = 0.0;
        double area_ratio = 0.0;
        double area_similarity = 0.0;
        double cover_small = 0.0;
        double strict_score = 0.0;
        double edge_score = 0.0;
    };

    double iou_threshold = options.staged_iou_threshold >= 0.0 ? options.staged_iou_threshold : lambda;
    double coverage_threshold = options.staged_coverage_threshold >= 0.0
                                ? options.staged_coverage_threshold
                                : (options.staged_fan_aware ? 0.32 : lambda);
    double area_similarity_threshold = options.staged_area_similarity_threshold;
    double area_ratio_limit = options.staged_area_ratio_limit >= 0.0
                              ? options.staged_area_ratio_limit
                              : (options.staged_fan_aware ? 1.0 / area_similarity_threshold : 1.0 / lambda);

    Localization rtree2(polys2);
    std::vector<double> areas1(polys1.size(), 0.0);
    std::vector<double> areas2(polys2.size(), 0.0);
    for (int i = 0; i < static_cast<int>(polys1.size()); ++i) {
        areas1[i] = polygon_area_abs(polys1[i]);
    }
    for (int j = 0; j < static_cast<int>(polys2.size()); ++j) {
        areas2[j] = polygon_area_abs(polys2[j]);
    }

    std::vector<Candidate> candidates;
    std::vector<int> fan_degree1(polys1.size(), 0);
    std::vector<int> fan_degree2(polys2.size(), 0);

    int num_stage_threads = std::max(1, options.num_threads);
    num_stage_threads = std::min(num_stage_threads, static_cast<int>(std::max<size_t>(polys1.size(), 1)));
    std::vector<std::vector<Candidate>> thread_candidates(num_stage_threads);
    std::vector<std::vector<int>> thread_fan_degree2(num_stage_threads, std::vector<int>(polys2.size(), 0));
    std::vector<std::thread> stage_threads;

    auto stage_worker = [&](int thread_id, int begin_i, int end_i) {
        auto& local_candidates = thread_candidates[thread_id];
        auto& local_fan_degree2 = thread_fan_degree2[thread_id];

        for (int i = begin_i; i < end_i; ++i) {
            double area1 = areas1[i];
            if (area1 <= 0.0) continue;

            std::vector<int> neighbors;
            rtree2.get_neighbors(polys1[i], &neighbors);

            for (int j : neighbors) {
                double area2 = areas2[j];
                if (area2 <= 0.0) continue;

                double inter_area = intersection_area_abs_outer(polys1[i], polys2[j]);
                if (inter_area <= 0.0) continue;

                double union_area = area1 + area2 - inter_area;
                if (union_area <= 0.0) continue;

                double iou = inter_area / union_area;
                double coverage1 = inter_area / area1;
                double coverage2 = inter_area / area2;
                double min_area = std::min(area1, area2);
                double max_area = std::max(area1, area2);
                double area_ratio = max_area / std::max(min_area, 1e-12);
                double area_similarity = min_area / std::max(max_area, 1e-12);
                double cover_small = inter_area / std::max(min_area, 1e-12);
                double pure_support = 0.65 * cover_small + 0.35 * iou;
                double strict_score = 0.60 * pure_support + 0.40 * area_similarity;
                double edge_score = options.staged_fan_aware ? strict_score : iou;

                if (cover_small >= options.staged_fan_cover_small_threshold ||
                    iou >= options.staged_fan_iou_threshold) {
                    fan_degree1[i]++;
                    local_fan_degree2[j]++;
                }

                bool passes_lock_filter;
                if (options.staged_fan_aware) {
                    double fan_iou_floor = options.staged_iou_threshold >= 0.0 ? options.staged_iou_threshold : lambda;
                    bool passes_optional_iou = iou >= fan_iou_floor;
                    passes_lock_filter = passes_optional_iou &&
                                         strict_score >= options.staged_strict_score_threshold &&
                                         coverage1 >= coverage_threshold &&
                                         coverage2 >= coverage_threshold &&
                                         area_ratio <= area_ratio_limit &&
                                         area_similarity >= area_similarity_threshold;
                }
                else {
                    passes_lock_filter = iou >= iou_threshold &&
                                         coverage1 >= coverage_threshold &&
                                         coverage2 >= coverage_threshold &&
                                         area_ratio <= area_ratio_limit;
                }

                if (!passes_lock_filter) {
                    continue;
                }

                local_candidates.push_back({i, j, iou, coverage1, coverage2, area_ratio,
                                            area_similarity, cover_small, strict_score, edge_score});
            }
        }
    };

    int chunk_size = static_cast<int>((polys1.size() + num_stage_threads - 1) / num_stage_threads);
    for (int t = 0; t < num_stage_threads; ++t) {
        int begin_i = t * chunk_size;
        int end_i = std::min(static_cast<int>(polys1.size()), begin_i + chunk_size);
        stage_threads.emplace_back(stage_worker, t, begin_i, end_i);
    }
    for (auto& thread : stage_threads) {
        thread.join();
    }

    for (int t = 0; t < num_stage_threads; ++t) {
        for (int j = 0; j < static_cast<int>(polys2.size()); ++j) {
            fan_degree2[j] += thread_fan_degree2[t][j];
        }
    }
    size_t total_candidates = 0;
    for (const auto& local_candidates : thread_candidates) {
        total_candidates += local_candidates.size();
    }
    candidates.reserve(total_candidates);
    for (auto& local_candidates : thread_candidates) {
        candidates.insert(candidates.end(), local_candidates.begin(), local_candidates.end());
    }

    std::vector<int> best2_for1(polys1.size(), -1);
    std::vector<int> best1_for2(polys2.size(), -1);
    std::vector<double> best_score_for1(polys1.size(), -std::numeric_limits<double>::infinity());
    std::vector<double> best_score_for2(polys2.size(), -std::numeric_limits<double>::infinity());
    for (int cand_index = 0; cand_index < static_cast<int>(candidates.size()); ++cand_index) {
        const Candidate& cand = candidates[cand_index];
        if (cand.edge_score > best_score_for1[cand.i]) {
            best_score_for1[cand.i] = cand.edge_score;
            best2_for1[cand.i] = cand_index;
        }
        if (cand.edge_score > best_score_for2[cand.j]) {
            best_score_for2[cand.j] = cand.edge_score;
            best1_for2[cand.j] = cand_index;
        }
    }

    std::vector<StagedOneToOneMatch> locked_matches;
    std::vector<bool> used1(polys1.size(), false), used2(polys2.size(), false);
    std::vector<int> candidate_order(candidates.size());
    std::iota(candidate_order.begin(), candidate_order.end(), 0);
    std::sort(candidate_order.begin(), candidate_order.end(), [&](int a, int b) {
        return candidates[a].edge_score > candidates[b].edge_score;
    });

    for (int cand_index : candidate_order) {
        const Candidate& cand = candidates[cand_index];
        if (used1[cand.i] || used2[cand.j]) continue;
        if (best2_for1[cand.i] != cand_index || best1_for2[cand.j] != cand_index) continue;
        if (options.staged_fan_aware && (fan_degree1[cand.i] > 1 || fan_degree2[cand.j] > 1)) continue;

        used1[cand.i] = true;
        used2[cand.j] = true;
        locked_matches.push_back({
            polys1[cand.i].global_id,
            polys2[cand.j].global_id,
            cand.iou,
            cand.coverage1,
            cand.coverage2,
            cand.area_ratio,
            cand.area_similarity,
            cand.cover_small,
            cand.strict_score,
            fan_degree1[cand.i],
            fan_degree2[cand.j],
            cand.iou - lambda
        });
    }

    return locked_matches;
}

void write_staged_1to1_csv(
        const std::vector<StagedOneToOneMatch>& locked_matches,
        const std::vector<Polygon_wh>& polys1,
        const std::vector<Polygon_wh>& polys2,
        const std::string& path) {
    std::ofstream file(path + ".csv");
    file << "stage_match_id,set1_poly_id,set1_source_id,set2_poly_id,set2_source_id,"
         << "real_iou,coverage_set1,coverage_set2,area_ratio,area_similarity,cover_small,"
         << "strict_score,fan_degree_set1,fan_degree_set2,weight" << endl;

    int match_id = 0;
    for (const auto& match : locked_matches) {
        file << match_id++ << ","
             << match.poly1_id << "," << polys1[match.poly1_id].source_id << ","
             << match.poly2_id << "," << polys2[match.poly2_id].source_id << ","
             << std::fixed << std::setprecision(9)
             << match.iou << "," << match.coverage1 << "," << match.coverage2 << ","
             << match.area_ratio << "," << match.area_similarity << "," << match.cover_small << ","
             << match.strict_score << "," << match.fan_degree1 << "," << match.fan_degree2 << ","
             << match.weight << endl;
    }
}

struct RoadSegmentRecord {
    int road_id = -1;
    Segment segment;
    BGBox box;
};

struct RoadNetwork {
    std::vector<RoadSegmentRecord> segments;
    std::unordered_map<int, std::vector<int>> segments_by_road;
    bgi::rtree<RoadIndexValue, bgi::quadratic<16>> index;
};

struct SideDistribution {
    int pos = 0;
    int neg = 0;
    int near = 0;
    int far = 0;
    bool split = false;
};

struct MstRoadEval {
    int edge_count = 0;
    int crossed_edges = 0;
    std::set<int> crossed_road_ids;
};

double point_x(const Point& p) { return to_double(p.x()); }
double point_y(const Point& p) { return to_double(p.y()); }

double point_distance_xy(const Point& a, double x, double y) {
    double dx = point_x(a) - x;
    double dy = point_y(a) - y;
    return std::sqrt(dx * dx + dy * dy);
}

BGBox make_bgbox(double xmin, double ymin, double xmax, double ymax, double padding = 0.0) {
    return BGBox(BGPoint(xmin - padding, ymin - padding), BGPoint(xmax + padding, ymax + padding));
}

BGBox make_bgbox(const CGAL::Bbox_2& bbox, double padding = 0.0) {
    return make_bgbox(bbox.xmin(), bbox.ymin(), bbox.xmax(), bbox.ymax(), padding);
}

BGBox make_bgbox(const Segment& segment, double padding = 0.0) {
    CGAL::Bbox_2 bbox = segment.bbox();
    return make_bgbox(bbox, padding);
}

std::string csv_escape(const std::string& value) {
    if (value.find_first_of(",\"\n\r") == std::string::npos) return value;
    std::string escaped = "\"";
    for (char c : value) {
        if (c == '"') escaped += "\"\"";
        else escaped += c;
    }
    escaped += "\"";
    return escaped;
}

std::string join_ints(const std::vector<int>& values) {
    std::ostringstream oss;
    for (size_t i = 0; i < values.size(); ++i) {
        if (i) oss << "|";
        oss << values[i];
    }
    return oss.str();
}

std::string join_int_set(const std::set<int>& values) {
    std::ostringstream oss;
    bool first = true;
    for (int value : values) {
        if (!first) oss << "|";
        first = false;
        oss << value;
    }
    return oss.str();
}

std::string join_source_ids(const std::vector<int>& values, const std::vector<Polygon_wh>& polys) {
    std::ostringstream oss;
    for (size_t i = 0; i < values.size(); ++i) {
        if (i) oss << "|";
        int idx = values[i];
        if (idx >= 0 && idx < static_cast<int>(polys.size())) oss << polys[idx].source_id;
        else oss << idx;
    }
    return oss.str();
}

Point polygon_centroid_approx(const Polygon_wh& poly) {
    const Polygon& outer = poly.outer_boundary();
    std::vector<Point> vertices(outer.vertices_begin(), outer.vertices_end());
    if (vertices.size() < 3) {
        CGAL::Bbox_2 bbox = poly.bbox();
        return Point((bbox.xmin() + bbox.xmax()) / 2.0, (bbox.ymin() + bbox.ymax()) / 2.0);
    }

    double cross_sum = 0.0;
    double cx = 0.0;
    double cy = 0.0;
    for (size_t i = 0; i < vertices.size(); ++i) {
        const Point& p0 = vertices[i];
        const Point& p1 = vertices[(i + 1) % vertices.size()];
        double x0 = point_x(p0), y0 = point_y(p0);
        double x1 = point_x(p1), y1 = point_y(p1);
        double cross = x0 * y1 - x1 * y0;
        cross_sum += cross;
        cx += (x0 + x1) * cross;
        cy += (y0 + y1) * cross;
    }

    if (std::abs(cross_sum) < 1e-12) {
        CGAL::Bbox_2 bbox = poly.bbox();
        return Point((bbox.xmin() + bbox.xmax()) / 2.0, (bbox.ymin() + bbox.ymax()) / 2.0);
    }
    return Point(cx / (3.0 * cross_sum), cy / (3.0 * cross_sum));
}

std::vector<Point> centroids_for_ids(const std::vector<int>& ids, const std::vector<Polygon_wh>& polys) {
    std::vector<Point> points;
    points.reserve(ids.size());
    for (int id : ids) {
        if (id >= 0 && id < static_cast<int>(polys.size())) {
            points.push_back(polygon_centroid_approx(polys[id]));
        }
    }
    return points;
}

bool read_road_network(const std::string& path, RoadNetwork& network) {
    std::string open_path = path;
    SHPHandle handle = SHPOpen(open_path.c_str(), "rb");
    if (!handle && open_path.size() < 4) {
        handle = SHPOpen((open_path + ".shp").c_str(), "rb");
    }
    if (!handle && open_path.size() >= 4 && open_path.substr(open_path.size() - 4) != ".shp") {
        handle = SHPOpen((open_path + ".shp").c_str(), "rb");
    }
    if (!handle) return false;

    int entity_count = 0;
    int shape_type = 0;
    double min_bound[4], max_bound[4];
    SHPGetInfo(handle, &entity_count, &shape_type, min_bound, max_bound);

    std::vector<RoadIndexValue> index_values;
    for (int road_id = 0; road_id < entity_count; ++road_id) {
        SHPObject* object = SHPReadObject(handle, road_id);
        if (!object || object->nVertices < 2) {
            if (object) SHPDestroyObject(object);
            continue;
        }

        int part_count = std::max(1, object->nParts);
        for (int part = 0; part < part_count; ++part) {
            int start = object->nParts > 0 ? object->panPartStart[part] : 0;
            int end = (object->nParts > 0 && part + 1 < object->nParts) ? object->panPartStart[part + 1] : object->nVertices;
            for (int v = start; v + 1 < end; ++v) {
                Point p1(object->padfX[v], object->padfY[v]);
                Point p2(object->padfX[v + 1], object->padfY[v + 1]);
                if (CGAL::squared_distance(p1, p2) <= K::FT(1e-12)) continue;

                int segment_id = static_cast<int>(network.segments.size());
                RoadSegmentRecord record{road_id, Segment(p1, p2), make_bgbox(Segment(p1, p2))};
                network.segments.push_back(record);
                network.segments_by_road[road_id].push_back(segment_id);
                index_values.emplace_back(record.box, segment_id);
            }
        }
        SHPDestroyObject(object);
    }

    SHPClose(handle);
    network.index = bgi::rtree<RoadIndexValue, bgi::quadratic<16>>(index_values.begin(), index_values.end());
    return !network.segments.empty();
}

double segment_length_xy(const Segment& segment) {
    double dx = point_x(segment.source()) - point_x(segment.target());
    double dy = point_y(segment.source()) - point_y(segment.target());
    return std::sqrt(dx * dx + dy * dy);
}

double acute_angle_degrees(const Segment& a, const Segment& b) {
    double ax = point_x(a.target()) - point_x(a.source());
    double ay = point_y(a.target()) - point_y(a.source());
    double bx = point_x(b.target()) - point_x(b.source());
    double by = point_y(b.target()) - point_y(b.source());
    double al = std::sqrt(ax * ax + ay * ay);
    double bl = std::sqrt(bx * bx + by * by);
    if (al <= 0.0 || bl <= 0.0) return 0.0;
    double cosine = std::abs((ax * bx + ay * by) / (al * bl));
    cosine = std::max(-1.0, std::min(1.0, cosine));
    return std::acos(cosine) * 180.0 / PI;
}

bool line_intersection_xy(const Segment& a, const Segment& b, double& ix, double& iy) {
    double x1 = point_x(a.source()), y1 = point_y(a.source());
    double x2 = point_x(a.target()), y2 = point_y(a.target());
    double x3 = point_x(b.source()), y3 = point_y(b.source());
    double x4 = point_x(b.target()), y4 = point_y(b.target());
    double denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4);
    if (std::abs(denom) < 1e-12) return false;
    ix = ((x1 * y2 - y1 * x2) * (x3 - x4) - (x1 - x2) * (x3 * y4 - y3 * x4)) / denom;
    iy = ((x1 * y2 - y1 * x2) * (y3 - y4) - (y1 - y2) * (x3 * y4 - y3 * x4)) / denom;
    return true;
}

std::set<int> centerline_crossing_road_ids(
        const Segment& edge,
        const RoadNetwork& roads,
        const CommandLineOptions& options,
        const std::set<int>* selected_road_ids = nullptr) {
    std::vector<RoadIndexValue> hits;
    roads.index.query(bgi::intersects(make_bgbox(edge, options.road_endpoint_margin)), std::back_inserter(hits));

    std::set<int> crossed;
    for (const auto& hit : hits) {
        const RoadSegmentRecord& road_segment = roads.segments[hit.second];
        if (selected_road_ids && selected_road_ids->count(road_segment.road_id) == 0) continue;
        if (acute_angle_degrees(edge, road_segment.segment) < options.road_min_angle) continue;
        if (!CGAL::do_intersect(edge, road_segment.segment)) continue;

        double ix = 0.0, iy = 0.0;
        if (!line_intersection_xy(edge, road_segment.segment, ix, iy)) continue;
        if (point_distance_xy(edge.source(), ix, iy) <= options.road_endpoint_margin ||
            point_distance_xy(edge.target(), ix, iy) <= options.road_endpoint_margin) {
            continue;
        }
        crossed.insert(road_segment.road_id);
    }
    return crossed;
}

bool nearest_segment_on_road(const RoadNetwork& roads, int road_id, const Point& point, Segment& nearest, double& distance) {
    auto it = roads.segments_by_road.find(road_id);
    if (it == roads.segments_by_road.end()) return false;

    bool found = false;
    double best_sq = std::numeric_limits<double>::infinity();
    for (int segment_id : it->second) {
        const Segment& segment = roads.segments[segment_id].segment;
        double sq = to_double(CGAL::squared_distance(point, segment));
        if (sq < best_sq) {
            best_sq = sq;
            nearest = segment;
            found = true;
        }
    }
    distance = found ? std::sqrt(best_sq) : std::numeric_limits<double>::infinity();
    return found;
}

int signed_side_of_segment(const Segment& segment, const Point& point, double min_side_dist) {
    double distance = std::sqrt(to_double(CGAL::squared_distance(point, segment)));
    if (distance < min_side_dist) return 0;
    double ax = point_x(segment.source());
    double ay = point_y(segment.source());
    double bx = point_x(segment.target());
    double by = point_y(segment.target());
    double px = point_x(point);
    double py = point_y(point);
    double cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax);
    if (cross > 0.0) return 1;
    if (cross < 0.0) return -1;
    return 0;
}

SideDistribution side_distribution_for_road(const std::vector<Point>& points, const RoadNetwork& roads, int road_id, const CommandLineOptions& options) {
    SideDistribution dist;
    for (const Point& point : points) {
        Segment nearest;
        double road_distance = 0.0;
        if (!nearest_segment_on_road(roads, road_id, point, nearest, road_distance)) continue;
        if (options.road_max_road_dist > 0.0 && road_distance > options.road_max_road_dist) {
            dist.far++;
            continue;
        }
        int side = signed_side_of_segment(nearest, point, options.road_min_side_dist);
        if (side > 0) dist.pos++;
        else if (side < 0) dist.neg++;
        else dist.near++;
    }
    dist.split = dist.pos > 0 && dist.neg > 0;
    return dist;
}

double polygon_boundary_distance(const Polygon_wh& poly, const Point& point) {
    double best_sq = std::numeric_limits<double>::infinity();
    for (auto edge_it = poly.outer_boundary().edges_begin(); edge_it != poly.outer_boundary().edges_end(); ++edge_it) {
        best_sq = std::min(best_sq, to_double(CGAL::squared_distance(point, *edge_it)));
    }
    for (const auto& hole : poly.holes()) {
        for (auto edge_it = hole.edges_begin(); edge_it != hole.edges_end(); ++edge_it) {
            best_sq = std::min(best_sq, to_double(CGAL::squared_distance(point, *edge_it)));
        }
    }
    return std::sqrt(best_sq);
}

bool polygon_core_contains_point(const Polygon_wh& poly, const Point& point, double inset) {
    auto outer_side = poly.outer_boundary().bounded_side(point);
    if (outer_side == CGAL::ON_UNBOUNDED_SIDE) return false;
    for (const auto& hole : poly.holes()) {
        auto hole_side = hole.bounded_side(point);
        if (hole_side != CGAL::ON_UNBOUNDED_SIDE) return false;
    }
    if (inset <= 0.0) return true;
    return polygon_boundary_distance(poly, point) >= inset;
}

std::set<int> road_ids_passing_polygon_core(
        const Polygon_wh& poly,
        const RoadNetwork& roads,
        const CommandLineOptions& options) {
    std::vector<RoadIndexValue> hits;
    roads.index.query(bgi::intersects(make_bgbox(poly.bbox(), options.road_one_side_inset)), std::back_inserter(hits));

    std::map<int, double> inside_length_by_road;
    std::unordered_set<int> visited_segments;
    for (const auto& hit : hits) {
        int segment_id = hit.second;
        if (!visited_segments.insert(segment_id).second) continue;
        const RoadSegmentRecord& record = roads.segments[segment_id];
        const Segment& segment = record.segment;

        double length = segment_length_xy(segment);
        int steps = std::max(1, std::min(200, static_cast<int>(std::ceil(length / 1.0))));
        double inside_length = 0.0;
        for (int s = 0; s < steps; ++s) {
            double t = (static_cast<double>(s) + 0.5) / static_cast<double>(steps);
            double x = point_x(segment.source()) + t * (point_x(segment.target()) - point_x(segment.source()));
            double y = point_y(segment.source()) + t * (point_y(segment.target()) - point_y(segment.source()));
            if (polygon_core_contains_point(poly, Point(x, y), options.road_one_side_inset)) {
                inside_length += length / static_cast<double>(steps);
            }
        }
        inside_length_by_road[record.road_id] += inside_length;
    }

    std::set<int> road_ids;
    for (const auto& entry : inside_length_by_road) {
        if (entry.second >= options.road_min_inside_length) road_ids.insert(entry.first);
    }
    return road_ids;
}

MstRoadEval evaluate_mst_road_crossings(
        const std::vector<Point>& points,
        const RoadNetwork& roads,
        const CommandLineOptions& options,
        const std::set<int>* selected_road_ids = nullptr) {
    MstRoadEval result;
    const int n = static_cast<int>(points.size());
    if (n <= 1) return result;

    std::vector<bool> used(n, false);
    std::vector<double> best(n, std::numeric_limits<double>::infinity());
    std::vector<int> parent(n, -1);
    best[0] = 0.0;

    for (int iter = 0; iter < n; ++iter) {
        int u = -1;
        for (int i = 0; i < n; ++i) {
            if (!used[i] && (u == -1 || best[i] < best[u])) u = i;
        }
        if (u == -1) break;
        used[u] = true;
        for (int v = 0; v < n; ++v) {
            if (used[v] || u == v) continue;
            double dist = std::sqrt(to_double(CGAL::squared_distance(points[u], points[v])));
            if (dist < best[v]) {
                best[v] = dist;
                parent[v] = u;
            }
        }
    }

    for (int v = 1; v < n; ++v) {
        if (parent[v] < 0) continue;
        Segment edge(points[parent[v]], points[v]);
        if (segment_length_xy(edge) < options.road_min_edge_length) continue;
        result.edge_count++;
        std::set<int> crossed = centerline_crossing_road_ids(edge, roads, options, selected_road_ids);
        if (!crossed.empty()) {
            result.crossed_edges++;
            result.crossed_road_ids.insert(crossed.begin(), crossed.end());
        }
    }
    return result;
}

void write_road_postprocess_csv(
        Solution& sol,
        const std::vector<Polygon_wh>& polys1,
        const std::vector<Polygon_wh>& polys2,
        const RoadNetwork& roads,
        const CommandLineOptions& options,
        const std::string& path) {
    std::ofstream file(path + ".csv");
    file << "case_rank,match_id,type,weight,rule,road_count,crossed_edges,split_pos,split_neg,"
         << "road_ids,set1_poly_ids,set1_source_ids,set2_poly_ids,set2_source_ids,note" << endl;

    std::map<int, std::vector<int>> grouped_set1;
    std::map<int, std::vector<int>> grouped_set2;
    std::map<int, double> grouped_weight;
    std::vector<int> match_indices1 = sol.getMatchIndices(0);
    std::vector<int> match_indices2 = sol.getMatchIndices(1);
    std::vector<double> match_weights1 = sol.getMatchWeights(0);
    std::vector<double> match_weights2 = sol.getMatchWeights(1);

    for (int i = 0; i < static_cast<int>(match_indices1.size()); ++i) {
        int match_id = match_indices1[i];
        if (match_id < 0) continue;
        grouped_set1[match_id].push_back(i);
        grouped_weight[match_id] = match_weights1[i];
    }
    for (int i = 0; i < static_cast<int>(match_indices2.size()); ++i) {
        int match_id = match_indices2[i];
        if (match_id < 0) continue;
        grouped_set2[match_id].push_back(i);
        grouped_weight[match_id] = match_weights2[i];
    }

    std::map<std::string, int> rule_counts;
    int case_rank = 0;

    auto write_case = [&](int match_id, const std::string& type, double weight, const std::string& rule,
                          const std::set<int>& road_ids, int crossed_edges, int split_pos, int split_neg,
                          const std::vector<int>& set1, const std::vector<int>& set2, const std::string& note) {
        case_rank++;
        rule_counts[rule]++;
        file << case_rank << "," << match_id << "," << type << "," << std::fixed << std::setprecision(9) << weight << ","
             << rule << "," << road_ids.size() << "," << crossed_edges << "," << split_pos << "," << split_neg << ","
             << csv_escape(join_int_set(road_ids)) << ","
             << csv_escape(join_ints(set1)) << "," << csv_escape(join_source_ids(set1, polys1)) << ","
             << csv_escape(join_ints(set2)) << "," << csv_escape(join_source_ids(set2, polys2)) << ","
             << csv_escape(note) << endl;
    };

    std::set<int> all_match_ids;
    for (const auto& entry : grouped_set1) all_match_ids.insert(entry.first);
    for (const auto& entry : grouped_set2) all_match_ids.insert(entry.first);

    for (int match_id : all_match_ids) {
        const std::vector<int>& set1 = grouped_set1[match_id];
        const std::vector<int>& set2 = grouped_set2[match_id];
        if (set1.empty() || set2.empty()) continue;

        std::string type;
        if (set1.size() == 1 && set2.size() == 1) type = "1to1";
        else if (set1.size() == 1 || set2.size() == 1) type = "1toN";
        else type = "MtoN";

        double weight = grouped_weight[match_id];
        std::vector<Point> points1 = centroids_for_ids(set1, polys1);
        std::vector<Point> points2 = centroids_for_ids(set2, polys2);

        if (type == "1to1") {
            Segment connector(points1[0], points2[0]);
            std::set<int> crossed = centerline_crossing_road_ids(connector, roads, options);
            std::set<int> confirmed;
            int split_pos = 0, split_neg = 0;
            std::vector<Point> both_points = {points1[0], points2[0]};
            for (int road_id : crossed) {
                SideDistribution dist = side_distribution_for_road(both_points, roads, road_id, options);
                if (dist.split) {
                    confirmed.insert(road_id);
                    split_pos = std::max(split_pos, dist.pos);
                    split_neg = std::max(split_neg, dist.neg);
                }
            }
            if (!confirmed.empty()) {
                write_case(match_id, type, weight, "1to1_opposite_sides", confirmed, 1,
                           split_pos, split_neg, set1, set2, "centroids are on opposite sides of a road");
            }
        }
        else if (type == "1toN") {
            bool one_is_set1 = set1.size() == 1;
            const Polygon_wh& one_poly = one_is_set1 ? polys1[set1[0]] : polys2[set2[0]];
            const std::vector<Point>& many_points = one_is_set1 ? points2 : points1;
            std::set<int> road_inside = road_ids_passing_polygon_core(one_poly, roads, options);
            if (road_inside.empty()) continue;

            MstRoadEval mst_eval = evaluate_mst_road_crossings(many_points, roads, options, &road_inside);
            if (mst_eval.crossed_edges == 0) continue;

            std::set<int> confirmed;
            int split_pos = 0, split_neg = 0;
            for (int road_id : mst_eval.crossed_road_ids) {
                SideDistribution dist = side_distribution_for_road(many_points, roads, road_id, options);
                if (dist.split) {
                    confirmed.insert(road_id);
                    split_pos = std::max(split_pos, dist.pos);
                    split_neg = std::max(split_neg, dist.neg);
                }
            }
            if (!confirmed.empty()) {
                write_case(match_id, type, weight, "1toN_one_inside_many_opposite_sides", confirmed,
                           mst_eval.crossed_edges, split_pos, split_neg, set1, set2,
                           "road passes the one-side polygon core and separates many-side centroids");
            }
        }
        else {
            MstRoadEval eval1 = evaluate_mst_road_crossings(points1, roads, options);
            MstRoadEval eval2 = evaluate_mst_road_crossings(points2, roads, options);
            std::set<int> road_union = eval1.crossed_road_ids;
            road_union.insert(eval2.crossed_road_ids.begin(), eval2.crossed_road_ids.end());

            std::set<int> confirmed;
            int split_pos = 0, split_neg = 0;
            bool split1_any = false, split2_any = false;
            for (int road_id : road_union) {
                SideDistribution dist1 = side_distribution_for_road(points1, roads, road_id, options);
                SideDistribution dist2 = side_distribution_for_road(points2, roads, road_id, options);
                bool split1 = eval1.crossed_road_ids.count(road_id) > 0 && dist1.split;
                bool split2 = eval2.crossed_road_ids.count(road_id) > 0 && dist2.split;
                if (split1 || split2) {
                    confirmed.insert(road_id);
                    split1_any = split1_any || split1;
                    split2_any = split2_any || split2;
                    split_pos = std::max(split_pos, std::max(dist1.pos, dist2.pos));
                    split_neg = std::max(split_neg, std::max(dist1.neg, dist2.neg));
                }
            }

            if (!confirmed.empty()) {
                std::string rule = split1_any && split2_any ? "MtoN_both_sides_opposite"
                                  : (split1_any ? "MtoN_set1_opposite_only" : "MtoN_set2_opposite_only");
                write_case(match_id, type, weight, rule, confirmed,
                           eval1.crossed_edges + eval2.crossed_edges, split_pos, split_neg, set1, set2,
                           "one or both many-side sets have centroids on opposite road sides");
            }
        }
    }
    file.close();

    std::ofstream summary(path + "_summary.csv");
    summary << "metric,value" << endl;
    summary << "road_file," << csv_escape(options.road_shapefile) << endl;
    summary << "road_segments," << roads.segments.size() << endl;
    summary << "total_road_cases," << case_rank << endl;
    summary << "one_side_inset," << options.road_one_side_inset << endl;
    summary << "min_inside_length," << options.road_min_inside_length << endl;
    summary << "min_edge_length," << options.road_min_edge_length << endl;
    summary << "min_angle," << options.road_min_angle << endl;
    summary << "endpoint_margin," << options.road_endpoint_margin << endl;
    summary << "min_side_dist," << options.road_min_side_dist << endl;
    summary << "max_road_dist," << options.road_max_road_dist << endl;
    for (const auto& entry : rule_counts) {
        summary << entry.first << "," << entry.second << endl;
    }
}

//measuring the peak memory used by the process
size_t get_peak_memory_kb() {
    std::ifstream status_file("/proc/self/status");
    std::string line;
    while (std::getline(status_file, line)) {
        if (line.substr(0, 6) == "VmHWM:") { // VmHWM = High Water Mark (peak resident set size)
            std::istringstream iss(line);
            std::string key, value, unit;
            iss >> key >> value >> unit;
            return std::stoul(value); // in kilobytes
        }
    }
    return 0;
}

//takes two maps and a third map that contains the merged version of both maps with a union of all polygons with a common boundary
//decomposes the maps w.r.t. the merged map into separated subsets and saves them in a subfolder 'tmp' of the current folder
void run_NtoM_with_PreDecomposition(const CommandLineOptions& options) {
    //extract options
    std::string data_name = options.dataset_name;
    int num_threads = options.num_threads;
    SOLUTION_MODE sol_mode = options.mode;
    TREE_BUILD_MODE tree_mode = options.tree_mode;


    //retreive paths
    std::string file1 = "../input/" + data_name + "/" + data_name + "_1";
    std::string file2 = "../input/" + data_name + "/" + data_name + "_2";




    std::string folderTMP = "../input/" + data_name + "/tmp/";
    //create folder of it does not exist yet
    if (!fs::exists(folderTMP)) fs::create_directory(folderTMP);



    //overall timekeeping
    std::chrono::steady_clock::time_point begin = std::chrono::steady_clock::now();

    //read polygons from shapefile
    std::vector <Polygon_wh> polys1, polys2, merged_polys;
    int num_invalid1 = ReadShapeFile(file1, polys1, false,
                                     options.id_field_1.empty() ? std::nullopt : std::make_optional(options.id_field_1));
    int num_invalid2 = ReadShapeFile(file2, polys2, false,
                                     options.id_field_2.empty() ? std::nullopt : std::make_optional(options.id_field_2));

    cout << "read " << polys1.size() << " polygons from file 1. (" << num_invalid1 << " ignored due to invalid geometries)" << endl;
    cout << "read " << polys2.size() << " polygons from file 2. (" << num_invalid2 << " ignored due to invalid geometries)" << endl;


    //if a file with the merged information is already provided, load it, else compute the union and save it for
    //later use
    std::string fileMERGED = "../input/" + data_name + "/" + data_name + "_merged";
    if (fs::exists(fileMERGED + ".shp")){
        int num_invalid_merged = ReadShapeFile(fileMERGED, merged_polys, false, std::nullopt);
        cout << "read " << merged_polys.size() << " polygons from merged file. (" << num_invalid_merged << " ignored due to invalid geometries)"<< endl;

    }
    else {
        merged_polys = merge(polys1,polys2);
        writeToShapeFile(merged_polys, fileMERGED);
        cout << "computed " << merged_polys.size() << " components via merging." << endl;
    }



    //check if any polygon within the sets is non-simple, as this will lead to issues in the code
    //warn the user if a non-simple polygon is found
    for(auto* polyset: {&polys1,&polys2,&merged_polys}) {
        for(auto& p : *polyset)  {
            if(!p.outer_boundary().is_simple()) {
                //try to fix with usua
                auto fixed_boundary = PolygonOperations::fixIfNotSimple(p.outer_boundary());

                if (!fixed_boundary.is_simple()) {
                    cout << "WARNING: Found non-simple polygon in the input, that will be handled as its convex hull: ";
                    cout << "POLYGON((";
                    for(const auto& v : p.outer_boundary().vertices()) cout << std::fixed << v << ", ";
                    cout<<"))\n";

                    //replace polygon by the convex hull of
                    std::vector<Point> ch;
                    CGAL::convex_hull_2(p.outer_boundary().vertices_begin(),p.outer_boundary().vertices_end(),std::back_inserter(ch));

                    p.clear();
                    Polygon p_outer_b;
                    for(const auto& ch_p : ch) p_outer_b.push_back(ch_p);

                    int global_id = p.global_id;
                    std::string source_id = p.source_id;
                    p = Polygon_wh(p_outer_b);
                    p.global_id = global_id;
                    p.source_id = source_id;
                }
                else {
                    int global_id = p.global_id;
                    std::string source_id = p.source_id;
                    p = Polygon_wh(fixed_boundary);
                    p.global_id = global_id;
                    p.source_id = source_id;
                }



                assert(p.outer_boundary().is_simple() && "Could not simplify Polygon by replacing it with its convex hull!");
            }
        }
    }

    if (options.staged_1to1 && options.lambdas.size() != 1) {
        throw std::invalid_argument("--stage-1to1 currently supports a single -l value. Please run one lambda at a time.");
    }

    RoadNetwork road_network;
    if (!options.road_shapefile.empty()) {
        cout << "Reading road centerlines for post-match diagnostics: " << options.road_shapefile << endl;
        if (!read_road_network(options.road_shapefile, road_network)) {
            throw std::runtime_error("Could not read road shapefile or no valid road segments were found: " + options.road_shapefile);
        }
        cout << "read " << road_network.segments.size() << " road segments for post-match diagnostics." << endl;
    }

    std::vector<Polygon_wh> output_polys1 = polys1;
    std::vector<Polygon_wh> output_polys2 = polys2;
    std::vector<StagedOneToOneMatch> staged_locked_matches;

    if (options.staged_1to1) {
        const double stage_lambda = options.lambdas.front();
        cout << "Starting staged high-confidence 1:1 pre-matching." << endl;
        staged_locked_matches = find_staged_1to1_matches(polys1, polys2, stage_lambda, options);

        std::vector<bool> locked1(output_polys1.size(), false), locked2(output_polys2.size(), false);
        for (const auto& match : staged_locked_matches) {
            if (match.poly1_id >= 0 && match.poly1_id < locked1.size()) locked1[match.poly1_id] = true;
            if (match.poly2_id >= 0 && match.poly2_id < locked2.size()) locked2[match.poly2_id] = true;
        }

        std::vector<Polygon_wh> remaining1, remaining2;
        remaining1.reserve(polys1.size() - staged_locked_matches.size());
        remaining2.reserve(polys2.size() - staged_locked_matches.size());

        for (const auto& poly : output_polys1) {
            if (!locked1[poly.global_id]) remaining1.push_back(poly);
        }
        for (const auto& poly : output_polys2) {
            if (!locked2[poly.global_id]) remaining2.push_back(poly);
        }

        polys1 = remaining1;
        polys2 = remaining2;

        cout << "Locked " << staged_locked_matches.size() << " high-confidence 1:1 matches." << endl;
        cout << "Remaining for N:M solving: " << polys1.size() << " polygons in file 1, "
             << polys2.size() << " polygons in file 2." << endl;
    }

    //take time of entire decomposition
    std::chrono::steady_clock::time_point decomp_begin = std::chrono::steady_clock::now();

	//init r-trees of both datasets in order for quicker neighbor finding
	Localization rtree1(polys1);
	Localization rtree2(polys2);

	//get number of components
    int num_components = merged_polys.size();

    //set up intervals for the computation on the connected sets using multiple threads
    //the intervals will be used for the decomposition as well as the solving
    num_threads = std::min(num_threads, num_components);
    //set how many sets should be bundled into one task (1 batches)
    int sets_per_task = options.batch_size;
    int num_batches = num_components / sets_per_task;
    //there might be an additional smaller batch to consider all polygons
    bool last_batch_is_smaller = false;
    if (num_components % sets_per_task != 0) {
        num_batches++;
        last_batch_is_smaller = true;
    }

    std::vector<std::pair<int,int>> task_set_intervals;
    for(int t=0; t < num_batches;t++) {
        if (last_batch_is_smaller && t == num_batches - 1) {
            task_set_intervals.emplace_back((num_batches-1) * sets_per_task, num_components - 1);
            break;
        }
        task_set_intervals.emplace_back(t * sets_per_task, (t + 1) * sets_per_task - 1);
    }


    //create tasks to be handled by threads
    std::queue<DecompositionTask> decomp_tasks;
    for (const auto& t : task_set_intervals) {
        decomp_tasks.push((DecompositionTask){t, options.batch_size,data_name});
    }


    cout << "Starting Decomposition into connected sets.\n\n";

    //start status thread
    std::atomic<int> processed_counter(0);
    std::thread status_thread(Threading::statusTHREAD, std::ref(processed_counter),num_components);

    //init mutexes
    std::mutex queue_mutex;
    std::condition_variable cv;
    std::atomic<bool> done_flag(false);

    //start worker threads
    std::vector<std::thread> decomp_threads;
    for(int t=0; t < num_threads; t++) {
        decomp_threads.emplace_back(Threading::decompositionWorkerTHREAD,
                                    std::ref(decomp_tasks),std::ref(queue_mutex),std::ref(cv), std::ref(done_flag),
                                     std::ref(polys1), std::ref(polys2),std::ref(merged_polys),
                                     std::ref(rtree1), std::ref(rtree2),std::ref(processed_counter));
    }

    {
        std::lock_guard<std::mutex> lock(queue_mutex);
        done_flag = true;
    }
    cv.notify_all();

    //join threads
    for(int t=0; t < num_threads; t++) {
        decomp_threads[t].join();
    }


    //ensure the status thread finished
    processed_counter = num_components;
    status_thread.join();

	cout << "Completed inital decomposition into connected subsets." << endl;
    std::chrono::steady_clock::time_point decomp_end = std::chrono::steady_clock::now();
    double timing_decomp = std::chrono::duration_cast<std::chrono::nanoseconds>(decomp_end - decomp_begin).count() / 1e9;

    //initialize one global Gurobi Environment to avoid collisions on license check in multiple threads
    GRBEnv env = GRBEnv(true);
    //deactivate console logging
    env.set("LogToConsole", "0");
    //start environment
    env.start();


    //execute for all lambdas
    for (const auto& lambda : options.lambdas) {
        //initialize logger
        Logger logger("../export/" + data_name + "/" + options.log_name + ".csv");
        logger.setInstanceName(data_name);
        logger.setLambda(lambda);
        logger.setExploitMode(options.exploit_opt_props);
        if (options.tree_mode == TREE_BUILD_MODE::INFORMED) logger.setTreeMode("informed");
        else logger.setTreeMode("kruskal");
        if (options.mode == SOLUTION_MODE::OPT) logger.setSolMode("opt");
        else if (options.mode == SOLUTION_MODE::CANZAR3APPROX) logger.setSolMode("canzar3approx");
        if (options.objective == OBJECTIVE::JACCARD) logger.setObjectiveMode("jaccard");
        else if (options.objective == OBJECTIVE::JACCARD_HAUSDORFF)
            logger.setObjectiveMode("jaccard_hausdorff_"+to_string(options.objective_weights.first) + "_" + to_string(options.objective_weights.second));
        logger.setInputPolygons(polys1.size(),polys2.size());
        logger.setConnectedComponents(merged_polys.size());



        //make sure the target folder exists
        //define subfolder export name depending on objective
        std::string target_subfolder_obj = "lambda" + to_string((int)(lambda * 100));
        if (options.objective == OBJECTIVE::JACCARD_HAUSDORFF) {
            target_subfolder_obj = "hd-jac-" + to_string((int)(options.objective_weights.first * 100))
                                    + "-" + to_string((int)(options.objective_weights.second * 100));
        }
        if (options.staged_1to1) {
            target_subfolder_obj += "_" + options.staged_output_suffix;
        }


        std::string target_folder = "../export/" + data_name + "/" + target_subfolder_obj;
        //if the jaccard hausdorff objective is chosen, change output folder

        if(!fs::exists(target_folder)) fs::create_directories(target_folder);

        //measure time of global execution
        std::chrono::steady_clock::time_point exec_begin = std::chrono::steady_clock::now();

        //prepare thread task pool
        std::queue<ConnectedSetTask> solving_tasks;
        for (int i=0; i< num_batches; i++) {
            solving_tasks.push((ConnectedSetTask){data_name, lambda, options,i});
        }


        cout << "Starting to solve for lambda: " << lambda << ".\n\n";
        //measure time
        std::chrono::steady_clock::time_point solving_begin = std::chrono::steady_clock::now();

        //start status thread
        processed_counter = 0;
        status_thread = std::thread(Threading::statusTHREAD, std::ref(processed_counter), num_components);


        //start worker threads
        done_flag = false;
        std::vector<std::thread> set_threads(num_threads);
        for(int t=0; t < num_threads; t++) {
            set_threads[t] = std::thread(Threading::solvingWorkerTHREAD,
                                         std::ref(solving_tasks),std::ref(queue_mutex),std::ref(cv),std::ref(done_flag),
                                         std::ref(env), std::ref(processed_counter));
        }

        {
            std::lock_guard<std::mutex> lock(queue_mutex);
            done_flag = true;
        }
        cv.notify_all();

        //join threads
        for(int t=0; t < num_threads; t++) {
            set_threads[t].join();
        }

        // Ensure the status thread finishes
        processed_counter = num_components;
        status_thread.join();

        cout << "done, now combining solutions" << endl;

        //combine all part-solutions produced by the threads
        std::vector<int> set_ids;
        std::vector<std::pair<int,int>> set_sizes;
        std::vector<std::vector<double>> execution_times;
        Solution solved_remaining = Threading::combineThreadSolutions(data_name,num_batches,output_polys1.size(),output_polys2.size(),set_ids,
                                set_sizes,execution_times);

        Solution sol(output_polys1.size(), output_polys2.size());
        if (options.staged_1to1) {
            for (const auto& match : staged_locked_matches) {
                sol.addMatch({match.poly1_id}, {match.poly2_id}, match.weight);
            }
            sol.insert(solved_remaining);
        }
        else {
            sol = solved_remaining;
        }

        cout << "completing matching..." << endl;

        //complete global matching (setting negative match IDs for unmatched polygons)
        sol.completeMatching();

        //this is where the pure computation ends, take time and write to logger
        std::chrono::steady_clock::time_point exec_end = std::chrono::steady_clock::now();
        cout << "Logging..." << endl;
        std::vector<double> timings; timings.resize(6,0.0);
        timings[0] = timing_decomp;
        timings[5] = std::chrono::duration_cast<std::chrono::nanoseconds>(exec_end - exec_begin).count() / 1e9;
        for (int i=1; i<5; i++) {
            for (int j=0; j< execution_times.size(); j++) {
                timings[i] += execution_times[j][i-1];
            }
        }
        logger.setTimings(timings);
        logger.setMemoryUsage(get_peak_memory_kb());
        logger.setObjective(sol.getTargetValue());
        logger.setTotalNumMatches(sol.getMatchCount());
        logger.setMatchDistribution(sol.getMatchDistribution());
        logger.setObjectiveDistribution(sol.getObjectiveDistribution());
        logger.log();
        std::cout << "\x1b[1A\x1b[2K";
        cout << "Logging completed." << endl;

        //export the global solution
        std::string output_path1 = "../export/" + data_name + "/" + target_subfolder_obj + "/" + data_name + "1_matched_NtoM";
        std::string output_path2 = "../export/" + data_name + "/" + target_subfolder_obj + "/" + data_name + "2_matched_NtoM";
        std::string csv_output_path = "../export/" + data_name + "/" + target_subfolder_obj + "/" + data_name + "_data_NtoM";
        std::string analysis_output_path = "../export/" + data_name + "/" + target_subfolder_obj + "/" + data_name + "_analysis";

        //write labeled polygons to shapefiles
        writeToShapeFile(output_polys1, sol.getMatchIndices(0), sol.getMatchWeights(0), output_path1);
        writeToShapeFile(output_polys2, sol.getMatchIndices(1), sol.getMatchWeights(1), output_path2);
        //write analysis data to csvs
        writeToCSV(sol, output_polys1, output_polys2, csv_output_path);
        if (options.staged_1to1) {
            write_staged_1to1_csv(staged_locked_matches, output_polys1, output_polys2,
                                  "../export/" + data_name + "/" + target_subfolder_obj + "/" + data_name + "_stage1_locked_1to1");
        }
        if (!options.road_shapefile.empty()) {
            cout << "Running C++ road-side postprocess diagnostics..." << endl;
            write_road_postprocess_csv(sol, output_polys1, output_polys2, road_network, options,
                                       "../export/" + data_name + "/" + target_subfolder_obj + "/" + data_name + "_road_postprocess");
            cout << "Road-side postprocess diagnostics exported." << endl;
        }


        std::chrono::steady_clock::time_point end = std::chrono::steady_clock::now();
        cout << "Computed n:m matching and exported results. (" << std::chrono::duration_cast<std::chrono::seconds>(end - begin).count() << " [s])" << endl;
        cout << "Objective = " << sol.getTargetValue() << endl;
    }

    //cleanup tmp storage
    Threading::cleanup_temp_folder("../input/" + data_name + "/tmp/");

}

int main(int argc, char* argv[]) {
    try {
        CommandLineOptions options = parse_command_line(argc,argv);

        if (options.dataset_name.empty() ||options.lambdas.empty()) {
            std::cerr << "Error: Both -d and -l (or -lr) options are required." << endl;
            print_help();
            return 1;
        }

        run_NtoM_with_PreDecomposition(options);

        cout << "Completed matching " << options.dataset_name << " for lambda(s) ";
        for (const auto& l : options.lambdas) {cout << l << ", ";} cout << endl;

    } catch (const std::exception& ex) {
        std::cerr << "Error: " << ex.what() << endl;
        print_help();
        return 1;
    }


	return 0;
}
