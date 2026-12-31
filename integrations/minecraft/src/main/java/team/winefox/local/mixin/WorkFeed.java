package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.api.task.IFeedTask;
import com.github.tartaricacid.touhoulittlemaid.entity.ai.brain.task.MaidFeedOwnerTask;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Redirect;
import team.winefox.local.WorkGoods;

@Mixin(value=MaidFeedOwnerTask.class,remap=false)
abstract class WorkFeed {
    @Redirect(method="start(Lnet/minecraft/server/level/ServerLevel;Lcom/github/tartaricacid/touhoulittlemaid/entity/passive/EntityMaid;J)V",
        at=@At(value="INVOKE",target="Lcom/github/tartaricacid/touhoulittlemaid/api/task/IFeedTask;isFood(Lnet/minecraft/world/item/ItemStack;Lnet/minecraft/world/entity/player/Player;)Z"))
    private boolean pcar$food(IFeedTask task,ItemStack stack,Player player,ServerLevel level,EntityMaid m,long tick){
        return task.isFood(stack,player)&&WorkGoods.allowFood(m,stack);
    }
}
