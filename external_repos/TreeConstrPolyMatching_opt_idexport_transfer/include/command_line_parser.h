#ifndef POLYGONMATCHING_COMMAND_LINE_PARSER_H
#define POLYGONMATCHING_COMMAND_LINE_PARSER_H

#include <string>
#include <vector>
#include <optional>
#include <stdexcept>
#include <algorithm>

enum class TREE_BUILD_MODE {
    INFORMED,
    KRUSKAL
};

enum class SOLUTION_MODE {
    OPT,
    CANZAR3APPROX
};

enum class OBJECTIVE {
    JACCARD,
    JACCARD_HAUSDORFF,
};



//struct to store set command line options
struct CommandLineOptions {
    std::string dataset_name;
    std::string log_name = "log";
    std::vector<double> lambdas;
    int num_threads = 1; //set default to 1 thread
    bool exploit_opt_props = false;
    TREE_BUILD_MODE tree_mode = TREE_BUILD_MODE::INFORMED; // mode for how the trees are being built
    SOLUTION_MODE mode = SOLUTION_MODE::CANZAR3APPROX; //mode for setting the algorithm to either compute the optimal tree constraint matching or approximate it
    OBJECTIVE objective = OBJECTIVE::JACCARD;
    // weights for Jaccard-index and Hausdorff-distance, should the combined objective be chosen
    std::pair<double, double> objective_weights = std::make_pair(0.0, 0.0);
    std::string id_field_1 = "";
    std::string id_field_2 = "";
    int batch_size = 1000; //number of connected sets to be processed until dumping to binary file (higher -> more RAM)
    bool staged_1to1 = false;
    double staged_iou_threshold = -1.0;
    double staged_coverage_threshold = -1.0;
    double staged_area_ratio_limit = -1.0;
    std::string staged_output_suffix = "staged1to1";
    bool staged_fan_aware = false;
    double staged_strict_score_threshold = 0.46;
    double staged_area_similarity_threshold = 0.28;
    double staged_fan_cover_small_threshold = 0.20;
    double staged_fan_iou_threshold = 0.10;
    std::string road_shapefile = "";
    double road_one_side_inset = 2.0;
    double road_min_inside_length = 3.0;
    double road_min_edge_length = 1.0;
    double road_min_angle = 25.0;
    double road_endpoint_margin = 0.5;
    double road_min_side_dist = 2.0;
    double road_max_road_dist = 80.0;
};

void print_help();
CommandLineOptions parse_command_line(int argc, char* argv[]);

#endif //POLYGONMATCHING_COMMAND_LINE_PARSER_H
