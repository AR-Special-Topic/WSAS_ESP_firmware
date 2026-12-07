#pragma once

#include <functional>
#include <string>
#include <string_view>

namespace ppfr {
enum class SuiteAction { finished, reboot, error };

bool is_suite_request(std::string_view name);

// ppfr_root includes a trailing slash. The callback runs one profile and returns
// whether its run finished writing. A completed run may contain failed samples.
SuiteAction run_suite(const std::string &ppfr_root, const std::string &name, const std::string &build,
                      const std::function<bool(const char *, const std::string &)> &run_profile);
} // namespace ppfr
