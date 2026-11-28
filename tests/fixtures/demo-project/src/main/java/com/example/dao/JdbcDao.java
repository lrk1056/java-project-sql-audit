package com.example.dao;

import org.springframework.jdbc.core.JdbcTemplate;
import java.util.List;

public class JdbcDao {

    private JdbcTemplate jdbcTemplate;

    public List<?> findByName(String name) {
        String sql = "SELECT id, email FROM t_user WHERE user_name = '" + name + "'";
        return jdbcTemplate.queryForList(sql);
    }

    public Object byId(Long id) {
        return jdbcTemplate.queryForObject(
            "SELECT * FROM t_user WHERE id = ?", Long.class
        );
    }
}
