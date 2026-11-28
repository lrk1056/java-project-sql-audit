package com.example.mapper;

import com.example.entity.User;
import org.apache.ibatis.annotations.Select;
import java.util.List;

public interface UserAnnotationMapper {

    @Select("SELECT id, user_name FROM t_user WHERE status = #{status}")
    List<User> selectByStatus(Integer status);

    @Select({"<script>",
             "SELECT * FROM t_user",
             "<where>",
             "  <if test='name != null'>AND user_name = #{name}</if>",
             "</where>",
             "</script>"})
    List<User> selectByScript(String name);
}
