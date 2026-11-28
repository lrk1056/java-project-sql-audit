package com.example.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.baomidou.mybatisplus.core.conditions.query.QueryWrapper;
import com.example.entity.User;
import java.util.List;

public class UserService {

    private UserMapper userMapper;

    public List<User> findByWrapper(String name, String email) {
        LambdaQueryWrapper<User> wrapper = new LambdaQueryWrapper<>();
        wrapper.eq(StringUtils.hasText(name), User::getUserName, name)
               .likeRight(User::getEmail, email)
               .orderByDesc(User::getId);
        return userMapper.selectList(wrapper);
    }

    public User inlineQuery(Long id) {
        return userMapper.selectOne(
            new QueryWrapper<User>().eq("id", id).gt("gender", 0).last("LIMIT 1")
        );
    }

    public List<User> betweenQuery(Integer minAge, Integer maxAge) {
        QueryWrapper<User> qw = new QueryWrapper<>();
        qw.between("age", minAge, maxAge)
          .in("status", 1, 2, 3)
          .groupBy("gender")
          .orderByAsc("user_name");
        return userMapper.selectList(qw);
    }
}
