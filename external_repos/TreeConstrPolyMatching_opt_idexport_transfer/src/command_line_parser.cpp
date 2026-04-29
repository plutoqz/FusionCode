#include "../include/command_line_parser.h"

#include <iostream>
#include <sstream>

void print_help() {
    std::cout << "Usage: polygonmatching [-d dataset_name] [-l lambda]\n"
              << "Options:\n"
              << "  -d dataset_name      Provide the name of the dataset. There should be two Shapefiles\n"
              << "                       of SINGLE(!) Polygons with appendices _1 and _2.\n"
              << "                       The code expects it to be located in 'input/dataset_name'.\n"
              << "  -l lambda            Specify the parameter for lambda.\n"
              << "  XOR -lr lambda_range Specify multiple values for lambda as START_VALUE STEP_SIZE END_VALUE.\n"
              << "  -o                   (optional, default is jaccard) Specify the objective used for the matching (jaccard,jaccard-hd with two respective weights)."
              << "  -s                   (optional, default is off) Activates making use of the Lemmas of optimal solutions w.r.t. Jaccard Index as Preprocessing.\n"
              << "  -t threads           (optional, default 1) Specify the number of threads that will be used for computations on connected components.\n"
              << "  -r tRee_mode         (optional, default informed) Set the mode describing, how the trees are built (informed,kruskal).\n"
              << "  -m solution_mode     (optional, default is OPTIMAL) Specify, if the optimal solution (opt) or an approximation (3approx) should be computed.\n"
              << "  -e log_name          (optional, default is 'log') Specify the name of the log file with information about the solution that will be written.\n"
              << "  --id1 field          (optional) DBF field name of stable ID attribute in dataset 1.\n"
              << "  --id2 field          (optional) DBF field name of stable ID attribute in dataset 2.\n"
              << "  --stage-1to1         (optional) Lock high-confidence 1:1 matches before N:M solving.\n"
              << "  --stage-iou value    (optional) IoU threshold for staged 1:1; default: lambda.\n"
              << "  --stage-coverage value (optional) bidirectional coverage threshold; default: lambda.\n"
              << "  --stage-area-ratio value (optional) max larger/smaller area ratio; default: 1/lambda.\n"
              << "  --stage-fan-aware   (optional) avoid locking 1:1 candidates inside fan-like structures.\n"
              << "  --stage-strict-score value (optional) strict score threshold for fan-aware 1:1; default: 0.46.\n"
              << "  --stage-area-sim value (optional) min smaller/larger area similarity; default: 0.28.\n"
              << "  --stage-fan-cover value (optional) cover-small threshold for fan degree; default: 0.20.\n"
              << "  --stage-fan-iou value (optional) IoU threshold for fan degree; default: 0.10.\n"
              << "  --stage-suffix text  (optional) output suffix for staged runs; default: staged1to1.\n"
              << "  --roads path         (optional) road centerline shapefile for C++ post-match road diagnostics.\n"
              << "  --road-one-side-inset value (optional) core inset for one-side building road test; default: 2.0.\n"
              << "  --road-min-inside-length value (optional) min road length inside one-side core; default: 3.0.\n"
              << "  --road-min-edge-length value (optional) min MST edge length; default: 1.0.\n"
              << "  --road-min-angle value (optional) min crossing angle in degrees; default: 25.0.\n"
              << "  --road-endpoint-margin value (optional) ignore centroid-line endpoint touches; default: 0.5.\n"
              << "  --road-min-side-dist value (optional) min distance from road to count side; default: 2.0.\n"
              << "  --road-max-road-dist value (optional) max point-road distance for side split; default: 80.0.\n"
              << "  -h, --help           Display this help message.\n";
}

CommandLineOptions parse_command_line(int argc, char* argv[]) {
    CommandLineOptions options;
    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        if (arg == "-h" || arg == "--help") {
            print_help();
            exit(0);
        } else if (arg == "-d" && i + 1 < argc) {
            options.dataset_name = argv[++i];
        } else if (arg == "-l" && i + 1 < argc) {
            options.lambdas.push_back(atof(argv[++i]));
        } else if (arg == "-lr" && i + 3 < argc) {
            //collect all lambdas
            double l_min = atof(argv[++i]);
            double step_size = atof(argv[++i]);
            double l_max = atof(argv[++i]);
            //make up for rounding errors
            for (double l = l_min; l <= l_max+0.01; l += step_size) {
                options.lambdas.push_back(l);
            }
        } else if (arg == "-t" & i + 1 < argc) {
            options.num_threads = atoi(argv[++i]);
        } else if (arg == "-e" & i + 1 < argc) {
            options.log_name = argv[++i];
        } else if (arg == "-s") {
            options.exploit_opt_props = true;
        } else if (arg == "-m" & i + 1 < argc) {
            std::string mode_str = argv[++i];
            //transform to lower case for robustness
            std::transform(mode_str.begin(),mode_str.end(), mode_str.begin(),
                           [](unsigned char c){return std::tolower(c);});
            if(mode_str == "opt") {
                options.mode = SOLUTION_MODE::OPT;
            }
            else if(mode_str == "3approx") {
                options.mode = SOLUTION_MODE::CANZAR3APPROX;
            }
            else {
                throw std::invalid_argument("Unknown mode: " + mode_str + "! Use opt, 2approx, 3approx.");
            }
        } else if (arg == "-o" & i+1 < argc) {
            std::string obj_str = argv[++i];
            //transform to lower case for robustness
            std::transform(obj_str.begin(),obj_str.end(), obj_str.begin(),
                           [](unsigned char c){return std::tolower(c);});
            if (obj_str == "jaccard") {
                options.objective = OBJECTIVE::JACCARD;

            } else if (obj_str == "jaccard-hd") {
                options.objective = OBJECTIVE::JACCARD_HAUSDORFF;
                if (i + 2 < argc) {
                    double weight_jac = atof(argv[++i]);
                    double weight_hd = atof(argv[++i]);
                    options.objective_weights = std::make_pair(weight_jac, weight_hd);
                } else {
                    throw std::invalid_argument("No weights provided for multicriterial objective!");
                }
            }
            else {
                throw std::invalid_argument("Unknown objective: " + obj_str + "! Use jaccard, jaccard-hd (weight_jac weight_hd)");
            }

        } else if (arg == "-r" & i+1 < argc) {
            //transform to lower case for robustness
            std::string mode_str = argv[++i];
            std::transform(mode_str.begin(),mode_str.end(), mode_str.begin(),
                           [](unsigned char c){return std::tolower(c);});

            if (mode_str == "informed") {
                options.tree_mode = TREE_BUILD_MODE::INFORMED;
            }
            else if (mode_str == "kruskal") {
                options.tree_mode = TREE_BUILD_MODE::KRUSKAL;
            }
            else {
                throw std::invalid_argument("Unknown tree build mode: " + arg + "! Use informed or kruskal.");
            }
        } else if (arg == "--id1" && i + 1 < argc) {
            options.id_field_1 = argv[++i];
        } else if (arg == "--id2" && i + 1 < argc) {
            options.id_field_2 = argv[++i];
        } else if (arg == "--stage-1to1") {
            options.staged_1to1 = true;
        } else if (arg == "--stage-iou" && i + 1 < argc) {
            options.staged_iou_threshold = atof(argv[++i]);
        } else if (arg == "--stage-coverage" && i + 1 < argc) {
            options.staged_coverage_threshold = atof(argv[++i]);
        } else if (arg == "--stage-area-ratio" && i + 1 < argc) {
            options.staged_area_ratio_limit = atof(argv[++i]);
        } else if (arg == "--stage-fan-aware") {
            options.staged_fan_aware = true;
        } else if (arg == "--stage-strict-score" && i + 1 < argc) {
            options.staged_strict_score_threshold = atof(argv[++i]);
        } else if (arg == "--stage-area-sim" && i + 1 < argc) {
            options.staged_area_similarity_threshold = atof(argv[++i]);
        } else if (arg == "--stage-fan-cover" && i + 1 < argc) {
            options.staged_fan_cover_small_threshold = atof(argv[++i]);
        } else if (arg == "--stage-fan-iou" && i + 1 < argc) {
            options.staged_fan_iou_threshold = atof(argv[++i]);
        } else if (arg == "--stage-suffix" && i + 1 < argc) {
            options.staged_output_suffix = argv[++i];
        } else if (arg == "--roads" && i + 1 < argc) {
            options.road_shapefile = argv[++i];
        } else if (arg == "--road-one-side-inset" && i + 1 < argc) {
            options.road_one_side_inset = atof(argv[++i]);
        } else if (arg == "--road-min-inside-length" && i + 1 < argc) {
            options.road_min_inside_length = atof(argv[++i]);
        } else if (arg == "--road-min-edge-length" && i + 1 < argc) {
            options.road_min_edge_length = atof(argv[++i]);
        } else if (arg == "--road-min-angle" && i + 1 < argc) {
            options.road_min_angle = atof(argv[++i]);
        } else if (arg == "--road-endpoint-margin" && i + 1 < argc) {
            options.road_endpoint_margin = atof(argv[++i]);
        } else if (arg == "--road-min-side-dist" && i + 1 < argc) {
            options.road_min_side_dist = atof(argv[++i]);
        } else if (arg == "--road-max-road-dist" && i + 1 < argc) {
            options.road_max_road_dist = atof(argv[++i]);
        } else {
            throw std::invalid_argument("Unknown option: " + arg);
        }
    }
    return options;
}
