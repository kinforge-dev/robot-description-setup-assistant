#include <gtest/gtest.h>
#include <yaml-cpp/yaml.h>
#include <cstdlib>
#include <filesystem>
#include <set>
#include <string>
#include "robot_catalog_core/catalog.hpp"
#include "robot_catalog_core/json.hpp"

using robot_catalog::RobotCatalogCore;
using robot_catalog::RobotFilter;
using robot_catalog::RobotConfig;

static std::string yaml_path() {
  const char* p = std::getenv("RDSA_ROBOTS_YAML");
  return p ? p : "";
}

// Ids under `key` in the catalog files, read without the code under test. The
// catalog grows, so the tests compare with its content and not fixed counts.
static std::set<std::string> ids_in_yaml(const std::string& key) {
  std::set<std::string> ids;
  for (const auto& entry : std::filesystem::recursive_directory_iterator(yaml_path())) {
    if (entry.path().extension() != ".yml") continue;
    for (const auto& item : YAML::LoadFile(entry.path().string())[key]) {
      ids.insert(item.first.as<std::string>());
    }
  }
  return ids;
}

template <typename T>
static std::set<std::string> ids_of(const T& items) {
  std::set<std::string> ids;
  for (const auto& item : items) ids.insert(item.id);
  return ids;
}

class CatalogTest : public ::testing::Test {
protected:
  RobotCatalogCore cat;
  void SetUp() override { cat.load(yaml_path()); }
};

TEST_F(CatalogTest, LoadsAllRobotsAndCategories) {
  ASSERT_FALSE(ids_in_yaml("robots").empty());
  EXPECT_EQ(ids_of(cat.getAllRobots()), ids_in_yaml("robots"));
  EXPECT_EQ(ids_of(cat.getCategories()), ids_in_yaml("categories"));
}

TEST_F(CatalogTest, Ur3Fields) {
  RobotConfig r;
  ASSERT_TRUE(cat.getRobotById("ur3", r));
  EXPECT_EQ(r.display_name, "UR3");
  EXPECT_EQ(r.urdf_package, "ur_description");
  EXPECT_EQ(r.category, "universal_robots");
  EXPECT_EQ(r.specifications.degrees_of_freedom, 6);
  EXPECT_DOUBLE_EQ(r.specifications.payload_kg, 3.0);
  EXPECT_TRUE(r.specifications.collaborative);
}

TEST_F(CatalogTest, FilterByCategory) {
  RobotFilter f;
  f.category = "universal_robots";
  EXPECT_EQ(cat.filterRobots(f).size(), 9u);
}

TEST_F(CatalogTest, EmptyFilterReturnsAll) {
  EXPECT_EQ(cat.filterRobots(RobotFilter{}).size(), ids_in_yaml("robots").size());
}

TEST_F(CatalogTest, SearchCaseInsensitive) {
  EXPECT_EQ(cat.searchRobots("ur3").size(), cat.searchRobots("UR3").size());
  EXPECT_GT(cat.searchRobots("ur3").size(), 0u);
}

TEST_F(CatalogTest, SearchIgnoresPunctuationAndOrder) {
  auto found = cat.searchRobots("u-r3e universal");
  ASSERT_EQ(found.size(), 1u);
  EXPECT_EQ(found[0].id, "ur3e");
  EXPECT_TRUE(cat.searchRobots("ur3e notarobot").empty());
}

TEST_F(CatalogTest, JsonRoundtripShape) {
  auto j = robot_catalog::robots_to_json(cat.getAllRobots());
  EXPECT_NE(j.find("\"id\":\"ur3\""), std::string::npos);
  EXPECT_EQ(j.front(), '[');
}
