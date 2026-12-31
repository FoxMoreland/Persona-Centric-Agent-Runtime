package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.entity.ai.brain.task.*;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.ai.memory.NearestVisibleLivingEntities;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Redirect;
import team.winefox.local.WorkGoods;
import java.util.function.Predicate;
import java.util.stream.Stream;

@Mixin(value={MaidMilkTask.class,MaidShearTask.class,MaidFeedAnimalTask.class},remap=false)
abstract class WorkAnimal {
    @Redirect(method="start(Lnet/minecraft/server/level/ServerLevel;Lcom/github/tartaricacid/touhoulittlemaid/entity/passive/EntityMaid;J)V",
        at=@At(value="INVOKE",target="Lnet/minecraft/world/entity/ai/memory/NearestVisibleLivingEntities;find(Ljava/util/function/Predicate;)Ljava/util/stream/Stream;"))
    private Stream<LivingEntity> pcar$specified(NearestVisibleLivingEntities seen, Predicate<LivingEntity> p,
            ServerLevel level,EntityMaid m,long tick){
        return seen.find(p).filter(e->WorkGoods.aim(m,e));
    }
}
